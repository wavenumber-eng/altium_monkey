"""Project-to-SVG illustration orchestration, independent of CLI argument parsing.

One job owns geometry and layer caches across boards, variants and views. Variant
population is applied after shared artwork is built; authored documents stay intact.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING

from ._cruncher_console import CruncherUI

from altium_monkey.altium_pcb_special_strings import (
    normalize_project_parameters,
    substitute_pcb_special_strings,
)

from .altium_cruncher_pcb_svg_config import PcbSvgConfig
from .altium_cruncher_pcb_workflow import (
    CruncherPcbRenderInput,
    iter_pcb_render_inputs,
    load_design_for_pcb_input,
)
from .pcb_illustration_config import illustration_view_side
from .pcb_illustration_variants import IllustrationVariant, illustration_variants
from .pcb_svg_engine import BoardSvgSession, OutputRequest
from .pcb_svg_overlays import pcb_svg_overlays
from .pcb_svg_render_job import PcbSvgRenderJob
from .toon_gallery import _ToonGalleryArtifact

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc

log = logging.getLogger(__name__)


def _load_project_boards(
    input_file: Path,
    config: PcbSvgConfig,
    render_job: PcbSvgRenderJob,
    *,
    variant_name: str | None,
    all_variants: bool,
    ui: CruncherUI | None,
) -> tuple[list[CruncherPcbRenderInput], list[IllustrationVariant]]:
    log.info("Loading project/board context: %s", input_file)
    t_ctx = time.perf_counter()
    with render_job.measure("project", board=str(input_file)):
        if ui is not None:
            with ui.spinner(f"Loading {input_file.name}..."):
                design, source = load_design_for_pcb_input(input_file, load_schematics=False)
        else:
            design, source = load_design_for_pcb_input(input_file, load_schematics=False)
    log.debug("Loaded design context: %s", source)
    variants = illustration_variants(design, variant=variant_name, all_variants=all_variants)
    log.info("Loading selected PCB documents")
    with render_job.measure("load_boards", board=str(input_file)):
        if ui is not None:
            with ui.spinner("Loading selected PCB documents..."):
                boards = iter_pcb_render_inputs(design, pcbdoc_selector=config.global_options.pcbdoc)
        else:
            boards = iter_pcb_render_inputs(design, pcbdoc_selector=config.global_options.pcbdoc)
    if not boards:
        raise ValueError(f"No PCB matched in {input_file}")
    if ui is not None:
        ui.step_ok(
            "Loaded board",
            f"{len(boards)} board(s), {len(variants)} variant(s)",
            elapsed_s=time.perf_counter() - t_ctx,
        )
    return boards, list(variants)


def render_project(
    input_file: Path,
    config: PcbSvgConfig,
    output_dir: Path,
    *,
    render_job: PcbSvgRenderJob,
    variant_name: str | None = None,
    all_variants: bool = False,
    ui: CruncherUI | None = None,
) -> list[_ToonGalleryArtifact]:
    """Resolve project metadata once, then render its selected boards/populations."""
    boards, variants = _load_project_boards(
        input_file,
        config,
        render_job,
        variant_name=variant_name,
        all_variants=all_variants,
        ui=ui,
    )
    common_dnp = frozenset.intersection(*(variant.excluded_designators for variant in variants))
    variant_scoped = bool(variant_name or all_variants)
    artifacts: list[_ToonGalleryArtifact] = []
    for render_input in boards:
        render_job.register_board(render_input.pcbdoc, excluded_designators=common_dnp)
        view_parameters = shared_view_parameters(
            render_input.pcbdoc, variants, render_input.project_parameters
        )
        for variant, parameters in zip(variants, view_parameters, strict=True):
            log.debug(
                "Variant %s: %d DNP components",
                variant.name or "base",
                len(variant.excluded_designators),
            )
            variant_output = output_dir / variant.folder if variant_scoped else output_dir
            with render_job.measure(
                "variant", board=str(render_input.pcb_path), variant=variant.name or "base"
            ):
                artifacts.extend(
                    render_board(
                        config,
                        render_input,
                        variant,
                        variant_output,
                        render_job=render_job,
                        variant_scoped=variant_scoped,
                        project=input_file.stem,
                        view_parameters=parameters,
                        ui=ui,
                    )
                )
    return artifacts


def shared_view_parameters(
    pcbdoc: AltiumPcbDoc,
    variants: Sequence[IllustrationVariant],
    board_parameters: Mapping[str, str] | None = None,
) -> list[Mapping[str, str]]:
    """Give variants whose parameters change no board text one shared Fab view.

    Project parameters reach the Fab view only through text special strings, so
    such variants draw the same board artwork. Each variant's own parameters
    are resolved over ``board_parameters``, the board's.
    """
    texts = [
        text.text_content
        for text in pcbdoc.texts
        if isinstance(text.text_content, str) and "." in text.text_content
    ]
    by_text: dict[tuple[str, ...], Mapping[str, str]] = {}
    result: list[Mapping[str, str]] = []
    for variant in variants:
        normalized = normalize_project_parameters(
            {**(board_parameters or {}), **variant.project_parameters}
        )
        resolved = tuple(
            substitute_pcb_special_strings(text, normalized) for text in texts
        )
        result.append(by_text.setdefault(resolved, variant.project_parameters))
    return result


def _render_single_board_view(
    session: BoardSvgSession,
    request: OutputRequest,
    config: PcbSvgConfig,
    render_input: CruncherPcbRenderInput,
    variant: IllustrationVariant,
    output_dir: Path,
    *,
    render_job: PcbSvgRenderJob,
    variant_scoped: bool,
    project: str,
    ui: CruncherUI | None,
) -> _ToonGalleryArtifact | None:
    view = request.view
    side = illustration_view_side(view)
    variant_label = variant.name or "base"
    log.info("Rendering %s / %s / %s", render_input.board_key, variant_label, view.name)
    t_view = time.perf_counter()
    if ui is not None:
        with ui.spinner(
            f"Rendering {render_input.board_key} / {variant_label} / {view.name}...",
            log_when_plain=False,
        ):
            svg = _render_toon_view(
                session, request, config, render_job, side, str(render_input.pcb_path)
            )
    else:
        svg = _render_toon_view(
            session, request, config, render_job, side, str(render_input.pcb_path)
        )
    if svg is None:
        if ui is not None:
            ui.step_err(f"{render_input.board_key} / {view.name}", "not written")
        return None
    svg_path = _toon_output_path(request.file, output_dir, variant_scoped)
    with render_job.measure("write_svg", view=view.name, side=side):
        svg_path.write_text(svg, encoding="utf-8")
    log.info("Wrote SVG: %s", svg_path)
    if ui is not None:
        rel = _relative_display_path(svg_path, output_dir)
        ui.step_ok(
            view.name,
            detail=f"({variant_label})",
            target=rel,
            elapsed_s=time.perf_counter() - t_view,
        )
    return _ToonGalleryArtifact(
        path=svg_path,
        project=project,
        board=render_input.board_key,
        variant=variant.name,
        view=view.name,
        side=side,
    )


def _relative_display_path(svg_path: Path, output_dir: Path) -> str:
    try:
        return svg_path.relative_to(output_dir).as_posix()
    except ValueError:
        return svg_path.name


def render_board(
    config: PcbSvgConfig,
    render_input: CruncherPcbRenderInput,
    variant: IllustrationVariant,
    output_dir: Path,
    *,
    render_job: PcbSvgRenderJob,
    variant_scoped: bool = False,
    project: str = "",
    view_parameters: Mapping[str, str] | None = None,
    ui: CruncherUI | None = None,
) -> list[_ToonGalleryArtifact]:
    pcbdoc = variant.board(render_input.pcbdoc)
    render_job.register_variant(pcbdoc, render_input.pcbdoc)
    own = variant.project_parameters if view_parameters is None else view_parameters
    parameters = {**render_input.project_parameters, **own}
    fab = render_job.fab(pcbdoc, parameters, render_input.context)
    session = BoardSvgSession(
        fab,
        config,
        board=render_input.board_key,
        source_name=render_input.pcb_path.name,
        overlays=pcb_svg_overlays(render_job),
        excluded_designators=variant.excluded_designators,
        display_document=pcbdoc,
        shared=render_job.shared_drawing(fab),
        query_view=render_job.query_view(fab),
        variant_name=variant.name,
    )
    requests, diagnostics = session.output_requests()
    for diagnostic in diagnostics:
        log.warning("Toon %s: %s", render_input.board_key, diagnostic["message"])
    view_requests = [req for req in requests if req.kind == "view"]
    if ui is not None and view_requests:
        ui.section(
            "Views",
            f"{render_input.board_key} / {variant.name or 'base'} ({len(view_requests)})",
        )
    artifacts: list[_ToonGalleryArtifact] = []
    for request in view_requests:
        artifact = _render_single_board_view(
            session,
            request,
            config,
            render_input,
            variant,
            output_dir,
            render_job=render_job,
            variant_scoped=variant_scoped,
            project=project,
            ui=ui,
        )
        if artifact is not None:
            artifacts.append(artifact)
    return artifacts


def _render_toon_view(
    session: BoardSvgSession,
    request: OutputRequest,
    config: PcbSvgConfig,
    render_job: PcbSvgRenderJob,
    side: str,
    board: str,
) -> str | None:
    view = request.view
    # Toon mirrors by its illustration side, not by any BOTTOM token.
    mirror = (
        view.mirror
        if view.mirror is not None
        else (config.global_options.mirror_bottom_view and side == "bottom")
    )
    # Diagnostics name the board by its source path, as released toon did.
    try:
        with render_job.measure("view", board=board, view=view.name, side=side):
            output = session.render(replace(request, mirrored=bool(mirror)))
    except (ValueError, LookupError) as error:
        # Never stop the command on one view's data.
        log.error("Toon view %s not written: %s", view.name, error)
        return None
    for diagnostic in output.diagnostics:
        log.warning("Toon %s: %s", view.name, diagnostic["message"])
    if output.result is None:
        log.error("Toon view %s not written: %s", view.name, output.error)
        return None
    return output.svg or output.result.svg


def _toon_output_path(file: str, output_dir: Path, variant_scoped: bool) -> Path:
    svg_path = Path(file)
    if not svg_path.is_absolute():
        svg_path = output_dir / svg_path
    if variant_scoped and not svg_path.resolve().is_relative_to(output_dir.resolve()):
        raise ValueError(
            "Variant outputs must stay inside their variant directory; use relative output_svg paths"
        )
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    return svg_path
