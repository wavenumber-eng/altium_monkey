"""Fast monochrome copper-layer PCB SVG plots for design-review bundles.

By default, ``acr dr`` renders fast, high-contrast black-and-white plots of each
populated copper layer with board outline, cutouts, drills, and slots (no slow
3D STEP HLR or component illustrations). Users who want full 3D assembly or
diode overlay views can pass ``--config`` / ``--views`` or run ``acr pcb-svg`` /
``acr toon`` directly.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import time
from typing import TYPE_CHECKING

from msgspec import UnsetType

if TYPE_CHECKING:
    from ._design_review_console import DesignReviewUI

from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.fab import Fab, FabView

from .altium_cruncher_pcb_svg_config import (
    PcbSvgConfig,
    _apply_cli_overrides,
    resolve_pcb_svg_config,
)
from .config_json import load_json_config
from .pcb_svg_engine import BoardSvgSession, OutputRequest
from .pcb_svg_overlays import pcb_svg_overlays
from .pcb_svg_render_job import PcbSvgRenderJob
from .virtual_layers_config import load_sibling_fab_virtual_layers

log = logging.getLogger(__name__)

_BW_COPPER_STYLES: dict[str, dict[str, object]] = {
    "copper_traces": {"enabled": True, "color": "#000000"},
    "copper_polygons": {"enabled": True, "color": "#000000"},
    "vias": {"enabled": True, "color": "#000000"},
    "smd_pads": {"enabled": True, "color": "#000000"},
    "through_hole_pads": {"enabled": True, "color": "#000000"},
    "board_outline": {"enabled": True, "color": "#000000", "line_width_mm": 0.12},
    "board_cutouts": {
        "enabled": True,
        "scope": "all",
        "color": "#000000",
        "hatch": True,
        "hatch_spacing_mm": 0.6,
        "hatch_angle_deg": 45,
        "hatch_line_width_mm": 0.06,
        "hatch_opacity": 0.45,
        "outline_opacity": 0.9,
        "outline_style": "dashed",
        "outline_dash_mm": 0.5,
        "outline_width_mm": 0.08,
        "label": "CUTOUT",
        "label_opacity": 0.75,
    },
    "drills": {
        "enabled": True,
        "plated_color": "#FFFFFF",
        "non_plated_color": "#FFFFFF",
        "opacity": 1,
        "outline": True,
        "outline_width_mm": 0.05,
        "respect_tenting": False,
    },
    "slots": {
        "enabled": True,
        "plated_color": "#FFFFFF",
        "non_plated_color": "#FFFFFF",
        "opacity": 1,
        "outline": True,
        "outline_width_mm": 0.05,
        "respect_tenting": False,
    },
}


@dataclass(frozen=True, slots=True)
class PcbBundleRenderResult:
    """Published PCB SVG artifacts for one board."""

    manifest_relpath: str
    layers: tuple[dict[str, object], ...]
    views: tuple[dict[str, object], ...]
    written_files: tuple[str, ...]
    warnings: tuple[str, ...]


def needs_file_backed_pcbdoc(options: object) -> bool:
    """Return True only when explicit config/views may require embedded 3D STEP models."""
    return bool(
        getattr(options, "config", None) is not None
        or getattr(options, "pcb_views", None) is not None
    )


def _is_populated_layer(view: FabView, key: str) -> bool:
    try:
        PcbLayerRef.parse(key)
    except ValueError:
        return False
    items = view.layer(key)
    return bool(items.lands or items.areas or items.strokes or items.clears)


def _populated_copper_layers(view: FabView) -> list[str]:
    """Return populated conductor layer tokens in stack order."""
    tokens: list[str] = []
    for row in view.layers():
        if row.role != "conductor" or not isinstance(row.base, UnsetType):
            continue
        if row.key not in tokens and _is_populated_layer(view, row.key):
            tokens.append(row.key)
    return tokens or ["TOP", "BOTTOM"]


def _load_pcb_svg_config_file(path: Path) -> PcbSvgConfig:
    raw = load_json_config(path)
    if not isinstance(raw, dict):
        raise ValueError(f"PCB SVG config must be a JSON object: {path}")
    return resolve_pcb_svg_config(raw)


def _apply_bw_plot_styles(config: PcbSvgConfig) -> None:
    """Configure high-contrast black-and-white copper plot styles for DR."""
    styles = config.global_options.styles
    for key, overrides in _BW_COPPER_STYLES.items():
        existing = styles.get(key)
        if isinstance(existing, dict):
            existing.update(overrides)
        else:
            styles[key] = dict(overrides)


def _resolve_dr_pcb_config(
    view: FabView,
    options: object,
) -> tuple[PcbSvgConfig, bool]:
    """Resolve PcbSvgConfig for DR, returning (config, is_custom_config).

    Default DR mode ignores sibling ``pcb.svg.config`` files (which typically
    enable heavy 3D assembly views for ``acr pcb-svg``) and produces fast
    monochrome copper-layer plots with board outline, cutouts, drills, and slots.
    """
    explicit_config = getattr(options, "config", None)
    if explicit_config is not None:
        cfg_path = Path(explicit_config)
        if not cfg_path.is_file():
            raise ValueError(f"PCB SVG config not found: {cfg_path}")
        config = _load_pcb_svg_config_file(cfg_path)
        _apply_cli_overrides(config, options)
        return config, True

    config = PcbSvgConfig.default()
    _apply_bw_plot_styles(config)
    config.layer_outputs["enabled"] = True
    config.layer_outputs["layers"] = _populated_copper_layers(view)
    config.layer_outputs["include_special_layers"] = [
        "BOARD_OUTLINE",
        "BOARD_CUTOUTS",
        "DRILLS",
        "SLOTS",
    ]
    config.layer_outputs["output_dir"] = "layers"

    explicit_views = getattr(options, "pcb_views", None)
    if explicit_views is None:
        # Keep DR fast and simple: copper plots only unless --views is requested.
        for view_cfg in config.views:
            view_cfg.enabled = False

    _apply_cli_overrides(config, options)
    return config, False


def _clean_output_relpath(request: OutputRequest, *, is_custom_config: bool) -> str:
    """Use clean board-relative paths inside pcb/ when using default config."""
    if is_custom_config:
        return request.file.replace("\\", "/")
    if request.kind == "layer":
        return f"layers/{request.name}.svg"
    return f"views/{request.name}.svg"


def _render_single_pcb_plot(
    session: BoardSvgSession,
    req: OutputRequest,
    req_idx: int,
    total_reqs: int,
    ui: DesignReviewUI | None,
) -> object:
    if ui is None:
        return session.render(req)
    with ui.spinner(
        f"Rendering PCB plot [{req_idx}/{total_reqs}] {req.name}...",
        log_when_plain=False,
    ):
        return session.render(req)


def _record_rendered_pcb_plot(
    req: OutputRequest,
    rel_in_pcb: str,
    rel_in_bundle: str,
    layer_manifest: dict[str, dict[str, object]],
    view_manifest: dict[str, dict[str, object]],
    layers_summary: list[dict[str, object]],
    views_summary: list[dict[str, object]],
) -> None:
    manifest_entry: dict[str, object] = {
        "file": rel_in_pcb,
        "layers": list(req.layers),
        "group_id": req.group_id,
        "mirrored": req.mirrored,
    }
    if req.kind == "layer":
        layer_manifest[req.name] = manifest_entry
        layers_summary.append({"name": req.name, "file": rel_in_bundle, "layers": list(req.layers)})
    else:
        view_manifest[req.name] = manifest_entry
        views_summary.append(
            {
                "name": req.name,
                "file": rel_in_bundle,
                "layers": list(req.layers),
                "mirrored": req.mirrored,
            }
        )


def _process_dr_pcb_request(
    *,
    session: BoardSvgSession,
    req: OutputRequest,
    req_idx: int,
    total_reqs: int,
    board_key: str,
    pcb_dir_rel: str,
    pcb_root: Path,
    is_custom: bool,
    warnings: list[str],
    written_files: list[str],
    layer_manifest: dict[str, dict[str, object]],
    view_manifest: dict[str, dict[str, object]],
    layers_summary: list[dict[str, object]],
    views_summary: list[dict[str, object]],
    ui: DesignReviewUI | None,
) -> None:
    rel_in_pcb = _clean_output_relpath(req, is_custom_config=is_custom)
    rel_in_bundle = f"{pcb_dir_rel}/{rel_in_pcb}"
    t_req = time.perf_counter()
    try:
        rendered = _render_single_pcb_plot(session, req, req_idx, total_reqs, ui)
    except (ValueError, LookupError) as error:
        warnings.append(f"{board_key} {req.name}: {error}")
        if ui is not None:
            ui.step_warn(f"PCB plot [{req_idx}/{total_reqs}] {req.name}:", str(error))
        return
    warnings.extend(
        f"{board_key} {req.name}: {diag.get('message', '')}"
        for diag in getattr(rendered, "diagnostics", ())
        if diag.get("severity") in {"warning", "error"}
    )
    svg_text = getattr(rendered, "svg", None)
    if getattr(rendered, "result", None) is None or svg_text is None:
        err = getattr(rendered, "error", None)
        if err:
            warnings.append(f"{board_key} {req.name}: {err}")
        return

    target = pcb_root.joinpath(*rel_in_pcb.split("/"))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(svg_text), encoding="utf-8")
    written_files.append(rel_in_bundle)
    if ui is not None:
        ui.step_ok(
            f"[{req_idx}/{total_reqs}] {req.name:<12}",
            target=rel_in_bundle,
            elapsed_s=time.perf_counter() - t_req,
        )
    else:
        log.info("PCB SVG: %s", rel_in_bundle)
    _record_rendered_pcb_plot(
        req, rel_in_pcb, rel_in_bundle, layer_manifest, view_manifest, layers_summary, views_summary
    )


def render_dr_pcb_graphics(
    *,
    pcbdoc: AltiumPcbDoc,
    fab: Fab,
    view: FabView,
    board_key: str,
    source_name: str,
    project_entry: Path,
    pcb_dir_rel: str,
    bundle_root: Path,
    options: object,
    job: PcbSvgRenderJob,
    ui: DesignReviewUI | None = None,
) -> PcbBundleRenderResult:
    """Render PCB SVG plots via BoardSvgSession into ``pcb_dir_rel``."""
    del pcbdoc
    config, is_custom = _resolve_dr_pcb_config(view, options)
    raw_vl, fab_path = load_sibling_fab_virtual_layers(project_entry)
    if raw_vl is not None and fab_path is not None:
        config.inherited_virtual_layers = raw_vl
        config.inherited_virtual_layers_source = fab_path
        if ui is not None:
            ui.step_info("Virtual opts", str(fab_path))
    session = BoardSvgSession(
        fab,
        config,
        board=board_key,
        source_name=source_name,
        overlays=pcb_svg_overlays(job),
        query_view=view,
    )
    requests, plan_diags = session.output_requests()
    warnings: list[str] = [
        f"{board_key}: {d.get('message', '')}"
        for d in plan_diags
        if d.get("severity") in {"warning", "error"}
    ]
    pcb_root = bundle_root.joinpath(*pcb_dir_rel.split("/"))
    pcb_root.mkdir(parents=True, exist_ok=True)
    layer_manifest: dict[str, dict[str, object]] = {}
    view_manifest: dict[str, dict[str, object]] = {}
    layers_summary: list[dict[str, object]] = []
    views_summary: list[dict[str, object]] = []
    written_files: list[str] = []
    if requests and ui is None:
        log.info("Rendering %d PCB plot(s) for %s...", len(requests), source_name)
    for req_idx, req in enumerate(requests, start=1):
        _process_dr_pcb_request(
            session=session,
            req=req,
            req_idx=req_idx,
            total_reqs=len(requests),
            board_key=board_key,
            pcb_dir_rel=pcb_dir_rel,
            pcb_root=pcb_root,
            is_custom=is_custom,
            warnings=warnings,
            written_files=written_files,
            layer_manifest=layer_manifest,
            view_manifest=view_manifest,
            layers_summary=layers_summary,
            views_summary=views_summary,
            ui=ui,
        )

    manifest_payload = {
        "schema": "pcb.svg.manifest.a0",
        "board": board_key,
        "source_input": source_name,
        "layer_outputs": layer_manifest,
        "views": view_manifest,
    }
    manifest_rel = f"{pcb_dir_rel}/manifest.json"
    (pcb_root / "manifest.json").write_text(
        json.dumps(manifest_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    written_files.append(manifest_rel)
    return PcbBundleRenderResult(
        manifest_relpath=manifest_rel,
        layers=tuple(layers_summary),
        views=tuple(views_summary),
        written_files=tuple(written_files),
        warnings=tuple(warnings),
    )


def build_fab_for_board(
    pcbdoc: AltiumPcbDoc,
    project_parameters: Mapping[str, str],
    variant: str | None,
    job: PcbSvgRenderJob,
) -> tuple[Fab, FabView]:
    """Build a single shared Fab + FabView for board summary, PnP, and SVG outputs."""
    from altium_monkey.fab import ContextOptions

    params = dict(project_parameters)
    if variant:
        params["VariantName"] = variant
    context = ContextOptions(variant=variant or "[No Variations]")
    fab = job.fab(pcbdoc, params, context)
    view = job.query_view(fab)
    return fab, view
