"""Assembly HLR overlays: component bodies projected by Geometer.

The engine draws the ``bounding_box`` mode itself. For ``outline`` and
``detail`` views this provider places one Geometer projection per STEP body
and traces extruded bodies, as the board's Fab view states them
(``bodies()``, ``models()``). Components overridden to ``bounding_box``, and
components whose bodies yield no linework, get the core component pad box.
On a panel, each embedded board copy's components are drawn as its child
board draws them, placed by the copy's repeat (``repeats()``,
``child(step)``); a copy's component whose bodies yield no linework gets the
box of its pads on the panel.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary

from .altium_cruncher_pcb_assembly_svg_base import (
    AssemblyBodies,
    AssemblyInstance,
    AssemblyOverlayPaint,
    Side,
    StepBody,
    SymbolMode,
    assembly_overlay_svg,
    collect_assembly_bodies,
    extruded_instances,
    step_instance,
)
from .altium_cruncher_pcb_designator_pads import DesignatorPads
from .altium_cruncher_pcb_svg_assembly_projection import (
    AssemblyProjectionCache,
    ProjectionKey,
)
from .contracts.generated import pcb_svg_report as wire
from .pcb_svg_board_copies import (
    BoardCopy,
    StepModelBytes,
    board_components,
    board_copies,
    component_face,
    copy_components,
    record_index,
)
from .pcb_svg_engine import OverlayProvider, OverlayRequest, OverlayResult
from .pcb_svg_fab import view_pad_fallback_fragment
from .pcb_svg_helpers import (
    fab_diagnostics_to_wire,
    style_enabled,
    synthetic_layer_metadata_attrs,
)
from .pcb_svg_hlr_options import HlrComponentPolicy
from .pcb_svg_render_job import PcbSvgRenderJob

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import FabComponent

_SIDES: dict[str, Side] = {"ASSEMBLY_HLR_TOP": "top", "ASSEMBLY_HLR_BOTTOM": "bottom"}
_LAYER_IDS = {"top": 9004, "bottom": 9005}
# Geometer failures are RuntimeErrors; invalid projection options are ValueErrors.
_PROJECTION_ERRORS = (RuntimeError, ValueError, OSError)

# One projection memo per render job, shared by its boards, variants and views.
_PROJECTIONS: WeakKeyDictionary[PcbSvgRenderJob, AssemblyProjectionCache] = (
    WeakKeyDictionary()
)


def assembly_hlr_overlays(job: PcbSvgRenderJob) -> dict[str, OverlayProvider]:
    """The ASSEMBLY_HLR_TOP and ASSEMBLY_HLR_BOTTOM providers of one render job."""
    provider = AssemblyHlrOverlay(job)
    return {token: provider for token in _SIDES}


class AssemblyHlrOverlay:
    """Draw one HLR token of one output on the job's Geometer workers."""

    def __init__(self, job: PcbSvgRenderJob) -> None:
        self._job = job

    def __call__(self, request: OverlayRequest) -> OverlayResult:
        from .altium_cruncher_pcb_svg_config import pcb_svg_virtual_family_enabled

        if not pcb_svg_virtual_family_enabled(
            request.session.config, "assembly_outlines"
        ) or not style_enabled(request.styles, "assembly_hlr"):
            return OverlayResult()
        side = _SIDES[request.token]
        with self._job.measure("layer", layer=request.token, side=side) as timing:
            timing["cache"] = "built"
            return self._render(request, side)

    def _render(self, request: OverlayRequest, side: Side) -> OverlayResult:
        from altium_monkey.fab.virtual import (
            VirtualDiagnosticCollector,
            lookup_designator_override,
            resolve_component_visibility,
        )

        from .pcb_svg_virtual_options import resolve_pcb_svg_virtual_settings
        from .virtual_layers_config import build_virtual_layer_options

        query = request.session.query_view
        v_settings = resolve_pcb_svg_virtual_settings(
            request.session.config, request.styles, view=request.request.view
        )
        v_opts = build_virtual_layer_options(
            v_settings, excluded_designators=request.session.excluded_designators
        )
        if v_opts.parameter_source == "pcb_then_schematic":
            self._job.ensure_schematic_params(query)
        vis_policy = v_opts.visibility
        ao_opts = v_opts.assembly_outlines
        vis_diagnostics = VirtualDiagnosticCollector()

        def is_visible(component: FabComponent) -> bool:
            ov = lookup_designator_override(ao_opts.overrides, component)
            return resolve_component_visibility(
                component,
                "assembly_outline",
                vis_policy,
                override=ov.enabled if ov is not None else None,
                visibility_mode=ao_opts.visibility_mode,
                view=query,
                parameter_source=v_opts.parameter_source,
                collector=vis_diagnostics,
            )

        hidden = frozenset(
            component.designator
            for component in board_components(query)
            if component_face(component) == side and not is_visible(component)
        )
        policy = HlrComponentPolicy.for_view(
            request.session.config,
            request.request.view,
            request.styles,
            _component_faces(query),
            side=side,
            hidden=hidden,
        )
        if policy.mode not in {"simple", "detail"}:
            return OverlayResult()
        try:
            policy.validate()
        except ValueError as error:
            return OverlayResult(
                diagnostics=(_failure(request.token, str(error), "configuration"),)
            )
        bodies = collect_assembly_bodies(
            query, side, self._model_bytes(request), skip=policy.skipped()
        )
        instances, diagnostics = self._step_instances(request, policy, bodies, side)
        instances.extend(
            extruded_instances(
                request.context,
                bodies,
                side=side,
                mode_for=lambda designator: _symbol_mode(policy.projection(designator)),
                round_digits=max(0, policy.options_for("").round_digits),
                copy_mode=_symbol_mode(policy.mode),
            )
        )
        fragments: list[str] = []
        if instances:
            fragments.append(self._overlay(request, policy, instances, side))
        boxes = self._pad_boxes(request, query, policy, instances, side)
        boxes.extend(
            _copy_pad_boxes(
                request,
                policy,
                bodies,
                instances,
                side,
                self._job.designator_pads(query),
                is_visible=is_visible,
            )
        )
        if boxes:
            fragments.append(_pad_box_group(request, side, boxes))
        diagnostics.extend(
            fab_diagnostics_to_wire(
                vis_diagnostics.to_tuple(), layer_token=request.token
            )
        )
        return OverlayResult(tuple(fragments), tuple(diagnostics))

    def _model_bytes(self, request: OverlayRequest) -> StepModelBytes:
        """A stated model's bytes by its step's and its id, from the job's
        one read of each model (``PcbSvgRenderJob.overlay_model_bytes``):
        of the view's board, or of a copy's child board."""
        query = request.session.query_view
        board = query.board().step

        def read(step: str, model: str) -> bytes:
            return self._job.overlay_model_bytes(
                query, None if step == board else step, model
            )

        return read

    def _step_instances(
        self,
        request: OverlayRequest,
        policy: HlrComponentPolicy,
        bodies: AssemblyBodies,
        side: Side,
    ) -> tuple[list[AssemblyInstance], list[wire.OutputDiagnostic]]:
        """Queue every projection of the view first, then place them in body order."""
        projections = _projections(self._job)
        pending = [(body, _submit(projections, policy, body)) for body in bodies.step]
        instances: list[AssemblyInstance] = []
        diagnostics: list[wire.OutputDiagnostic] = []
        for body, key in pending:
            try:
                if isinstance(key, Exception):
                    raise key
                geometry = projections.result(key)
            except _PROJECTION_ERRORS as error:
                diagnostics.append(_projection_failure(request.token, body, error))
                continue
            if not geometry.is_empty:
                instances.append(
                    step_instance(
                        request.context,
                        body,
                        key,
                        geometry,
                        side=side,
                        mode=_symbol_mode(
                            policy.mode
                            if body.copy is not None
                            else policy.projection(body.designator)
                        ),
                    )
                )
        return instances, diagnostics

    def _overlay(
        self,
        request: OverlayRequest,
        policy: HlrComponentPolicy,
        instances: Sequence[AssemblyInstance],
        side: Side,
    ) -> str:
        color, width = policy.paint_for("")
        paint = AssemblyOverlayPaint(
            color,
            width,
            _symbol_mode(policy.mode),
            {
                designator: policy.paint_for(designator)
                for designator in policy.overrides
                if policy.has_style(designator)
            },
        )
        return assembly_overlay_svg(
            request.context,
            instances,
            side=side,
            paint=paint,
            include_metadata=request.context.options.metadata,
        )

    def _pad_boxes(
        self,
        request: OverlayRequest,
        query: FabView,
        policy: HlrComponentPolicy,
        instances: Sequence[AssemblyInstance],
        side: Side,
    ) -> list[str]:
        """Pad fallbacks for bounding_box overrides, bodyless components, and
        bodies without linework, in record order: exact pad shape outline for
        single-pad parts (except explicit bounding_box), else the pad box."""
        drawn = {instance.component_index for instance in instances}
        pads = self._job.designator_pads(query)
        boxes: list[str] = []
        for component in sorted(board_components(query), key=record_index):
            index = record_index(component)
            if not _needs_pad_box(policy, component, index, drawn):
                continue
            color, width = policy.paint_for(component.designator)
            projection = policy.projection(component.designator)
            boxes.extend(
                view_pad_fallback_fragment(
                    pads,
                    request.context,
                    component,
                    side,
                    namespace=f"assembly-pad-box.{side}.{index}",
                    color=color,
                    stroke_width_mm=width,
                    allow_single_shape=projection != "bounding_box",
                )
            )
        return boxes


def _copy_pad_candidates(
    query: FabView,
    copies: Sequence[BoardCopy],
    bodies: AssemblyBodies,
    side: Side,
    *,
    is_visible: Callable[[FabComponent], bool],
) -> list[tuple[str, str, int, FabComponent]]:
    """Visible copy components on ``side`` in copy and record order, plus any
    unvisited copy component that carried a body on ``side``."""
    candidates: list[tuple[str, str, int, FabComponent]] = []
    seen: set[tuple[str, int]] = set()
    for copy in copies:
        child_side = copy.child_side(side)
        pairs = sorted(
            copy_components(query, copy),
            key=lambda pair: record_index(pair[1]),
        )
        for panel, child_comp in pairs:
            if component_face(child_comp) != child_side or not is_visible(child_comp):
                continue
            index = record_index(child_comp)
            seen.add((copy.id, index))
            candidates.append((copy.id, copy.token, index, panel))
    tokens = {copy.id: copy.token for copy in copies}
    for (copy_id, index), component in bodies.copy_with_bodies.items():
        if (copy_id, index) not in seen:
            candidates.append((copy_id, tokens[copy_id], index, component))
    return candidates


def _copy_pad_boxes(
    request: OverlayRequest,
    policy: HlrComponentPolicy,
    bodies: AssemblyBodies,
    instances: Sequence[AssemblyInstance],
    side: Side,
    pads: DesignatorPads,
    *,
    is_visible: Callable[[FabComponent], bool],
) -> list[str]:
    """Pad fallbacks for each board copy's visible undrawn components on this
    side of the panel (single-pad shape outline or pad bounding box), in the
    view's paint."""
    query = request.session.query_view
    copies = board_copies(query)
    if not copies:
        return []
    drawn = {(instance.copy, instance.copy_index) for instance in instances}
    color, width = policy.paint_for("")
    allow_single = policy.mode != "bounding_box"
    boxes: list[str] = []
    for copy_id, token, index, component in _copy_pad_candidates(
        query, copies, bodies, side, is_visible=is_visible
    ):
        if (copy_id, index) in drawn:
            continue
        boxes.extend(
            view_pad_fallback_fragment(
                pads,
                request.context,
                component,
                side,
                namespace=f"assembly-pad-box.{side}.copy.{token}.{index}",
                color=color,
                stroke_width_mm=width,
                allow_single_shape=allow_single,
                copy_id=copy_id,
            )
        )
    return boxes


def _projections(job: PcbSvgRenderJob) -> AssemblyProjectionCache:
    cache = _PROJECTIONS.get(job)
    if cache is None:
        cache = AssemblyProjectionCache(job.native_workers, job.model_cache)
        _PROJECTIONS[job] = cache
    return cache


def _submit(
    projections: AssemblyProjectionCache, policy: HlrComponentPolicy, body: StepBody
) -> ProjectionKey | Exception:
    """Queue a body's projection: the board's own with its component's
    options, a board copy's with the view's, seen from its child's side."""
    try:
        options = (
            policy.options_for(body.designator)
            if body.copy is None
            else replace(policy.options_for(""), side=body.side)
        )
        return projections.submit(
            model_hash=body.model_hash,
            step_bytes=body.step_bytes,
            pose_signature=body.pose_signature,
            transform_matrix=body.transform_matrix,
            options=options,
            model_label=body.model_label,
        )
    except _PROJECTION_ERRORS as error:
        return error


def _component_faces(query: FabView) -> dict[str, str]:
    """Each of the board's own components' face, by its designator."""
    return {
        component.designator: component_face(component)
        for component in sorted(board_components(query), key=record_index)
    }


def _needs_pad_box(
    policy: HlrComponentPolicy,
    component: FabComponent,
    index: int,
    drawn: Collection[int | None],
) -> bool:
    if component_face(component) != policy.side:
        return False
    projection = policy.projection(component.designator)
    if projection == "bounding_box":
        return True
    return projection != "none" and index not in drawn


def _pad_box_group(request: OverlayRequest, side: Side, boxes: Sequence[str]) -> str:
    attrs = [
        f'id="assembly-hlr-bounding-boxes-{side}"',
        'data-projection-mode="bounding_box"',
    ]
    if request.context.options.metadata:
        attrs.extend(
            synthetic_layer_metadata_attrs(
                _LAYER_IDS[side],
                key=f"ASSEMBLY_HLR_{side.upper()}",
                display_name=f"Assembly HLR {side.title()}",
            )
        )
    return "\n".join([f"<g {' '.join(attrs)}>", *boxes, "</g>"])


def _symbol_mode(projection: str) -> SymbolMode:
    return "simple" if projection == "simple" else "detail"


def _projection_failure(
    token: str, body: StepBody, error: Exception
) -> wire.OutputDiagnostic:
    owner = body.designator or f"component body {body.body_index}"
    return {
        "kind": "operation_failure",
        "severity": "warning",
        "message": (
            f"{token}: {owner} STEP projection of {body.model_label or 'its model'} "
            f"failed: {error}"
        ),
        "stage": "render",
        "failure_kind": "invalid_argument"
        if isinstance(error, ValueError)
        else "unclassified_operation",
    }


def _failure(token: str, message: str, stage: str) -> wire.OutputDiagnostic:
    return {
        "kind": "operation_failure",
        "severity": "warning",
        "message": f"{token}: {message}",
        "stage": "configuration" if stage == "configuration" else "query",
        "failure_kind": "invalid_argument"
        if stage == "configuration"
        else "invalid_selection",
    }
