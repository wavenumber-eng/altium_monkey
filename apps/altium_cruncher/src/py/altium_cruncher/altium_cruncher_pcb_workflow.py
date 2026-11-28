"""Local helpers for Altium-backed PCB command workflows."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import logging
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from altium_monkey.altium_design import AltiumDesign
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.fab import ContextOptions

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CruncherPcbRenderInput:
    """Resolved PCB render context for one board in a command workflow.
    ``context`` is the board's Fab context (``board_context``), and
    ``project_parameters`` its project's parameters (no ``VariantName``:
    the board is drawn with ``[No Variations]``)."""

    board_key: str
    pcb_path: Path
    pcbdoc: AltiumPcbDoc
    project_parameters: dict[str, str]
    context: ContextOptions = field(default_factory=lambda: {})


def board_context(
    project: Path | None,
    board: Path,
    *,
    lookup: bool = True,
    output_moment: datetime | None = None,
) -> ContextOptions:
    """The board's Fab context (``AltiumPcbDoc.fab``) through its Design's
    project: the PrjPcb ``project`` when it lists the board, else, with
    ``lookup``, the PrjPcb that lists the board (``find_board_project``),
    whose warnings are logged. Without either the context names no project
    and the Fab finds the board's own. Every board takes this Cruncher's
    version as the application build, which ``.Application_BuildNumber``
    draws where Altium draws its own build (AOD-068), as ``fab`` gives it,
    and ``output_moment`` (now by default) as the moment ``.Print_Date`` and
    ``.Print_Time`` draw, as an output of Altium's is dated (Rust
    ``design_review::pcb::board_context``)."""

    from altium_cruncher._version import __version__ as application_build

    moment = output_moment if output_moment is not None else datetime.now()
    context: ContextOptions = {
        "build_number": application_build,
        "moment": moment.isoformat(),
    }
    found = project.resolve() if project is not None else None
    if found is None or found.suffix.lower() != ".prjpcb" or not _lists(found, board):
        found = _looked_up(board) if lookup else None
    if found is not None:
        context["project"] = str(found)
    return context


def _lists(project: Path, board: Path) -> bool:
    """Whether the PrjPcb lists the board (the same file); one that cannot
    be read is logged and lists none."""

    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    try:
        listed = AltiumPrjPcb(project).get_pcbdoc_paths()
    except Exception as error:  # noqa: BLE001 - the board is still drawn
        log.warning(
            "%s: %s could not be read (%s: %s); the board is drawn with the "
            "project that lists it",
            board.name,
            project.name,
            type(error).__name__,
            error,
        )
        return False
    return board.resolve() in listed


def _looked_up(board: Path) -> Path | None:
    """The PrjPcb that lists the board (``find_board_project``), its
    warnings logged."""

    from altium_monkey.fab import find_board_project

    lookup = find_board_project(board)
    for item in lookup.diagnostics:
        log.warning("%s: %s %s: %s", board.name, item.severity, item.code, item.message)
    return lookup.project


def design_board_context(design: object, board: Path) -> ContextOptions:
    """A design's board's Fab context on the design's PrjPcb
    (``board_context``). A design with no PrjPcb file (a board loaded alone,
    or a pseudo project) names no project, as its loader's project lookup
    found none. ``VariantName`` is not among the parameters: the board is
    drawn with ``[No Variations]``."""
    filepath = getattr(getattr(design, "project", None), "filepath", None)
    project = Path(filepath) if filepath is not None else None
    if project is not None and not project.is_file():
        project = None
    return board_context(project, board, lookup=False)


def project_parameters(context: ContextOptions) -> dict[str, str]:
    """The parameters of the PrjPcb a board's Fab context names; none for
    no project or one that cannot be read."""

    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    project = context.get("project")
    if project is None:
        return {}
    try:
        return dict(AltiumPrjPcb(project).parameters)
    except Exception:  # noqa: BLE001 - the board is still drawn
        return {}


PCB_PROJECT_CONTEXT_MODES = ("auto", "none", "schematic")


def _normalize_pcb_project_context(value: str | None) -> str:
    raw = str(value or "auto").strip().lower().replace("_", "-")
    aliases = {
        "": "auto",
        "default": "auto",
        "legacy": "auto",
        "project": "schematic",
        "full": "schematic",
        "full-project": "schematic",
        "sch": "schematic",
        "schdocs": "schematic",
        "board": "none",
        "board-only": "none",
        "pcbdoc": "none",
        "off": "none",
        "false": "none",
    }
    mode = aliases.get(raw, raw)
    if mode not in PCB_PROJECT_CONTEXT_MODES:
        raise ValueError(
            "project_context must be one of: " + ", ".join(PCB_PROJECT_CONTEXT_MODES)
        )
    return mode


def load_design_for_pcb_input(
    input_file: Path,
    *,
    project_context: str | None = "auto",
    load_schematics: bool = True,
) -> tuple["AltiumDesign", str]:
    """
    Load an AltiumDesign from a PcbDoc/PrjPcb input.

    Returns ``(design, source_tag)`` where source_tag records whether the input
    was a project, a board-only document, or a PcbDoc with discovered project
    context.

    PCB-only consumers can disable schematic parsing while retaining project
    discovery, project parameters and variants. Other consumers keep the full
    design-loading behavior by default.
    """
    from altium_monkey.altium_design import AltiumDesign

    resolved_input = Path(input_file).resolve()
    context_mode = _normalize_pcb_project_context(project_context)
    suffix = resolved_input.suffix.lower()
    if suffix == ".prjpcb":
        return _load_design_from_prjpcb(
            resolved_input, context_mode, load_schematics=load_schematics
        )
    if suffix != ".pcbdoc":
        raise ValueError(f"Unsupported PCB design input type: {suffix}")

    if context_mode == "none":
        return AltiumDesign.from_pcbdoc(resolved_input), "pcbdoc_board_only"

    discovered = _discover_project_context(
        resolved_input, context_mode, load_schematics=load_schematics
    )
    if discovered is not None:
        return discovered, "pcbdoc_with_project_context"
    return _load_pseudo_project(resolved_input, load_schematics=load_schematics)


def _discover_project_context(
    resolved_input: Path,
    context_mode: str,
    *,
    load_schematics: bool,
) -> AltiumDesign | None:
    """The design of the PrjPcb that lists the board, found as every Fab
    command finds it (``altium_monkey.fab.find_board_project``: beside the
    board, then each folder above it, the first by name), or None."""
    from altium_monkey.fab import find_board_project

    lookup = find_board_project(resolved_input)
    for item in lookup.diagnostics:
        log.warning("%s: %s", item.code, item.message)
    if lookup.project is None:
        return None
    design, _ = _load_design_from_prjpcb(
        lookup.project, context_mode, load_schematics=load_schematics
    )
    log.info(
        "Resolved project context for %s via %s",
        resolved_input.name,
        lookup.project.name,
    )
    return design


def _load_pseudo_project(
    resolved_input: Path,
    *,
    load_schematics: bool,
) -> tuple[AltiumDesign, str]:
    from altium_monkey.altium_design import AltiumDesign
    from altium_monkey.altium_netlist_options import NetlistOptions
    from altium_monkey.altium_prjpcb import AltiumPrjPcb
    from altium_monkey.altium_schdoc import AltiumSchDoc

    pseudo_prj_path = resolved_input.parent / f"{resolved_input.stem}__pseudo.PrjPcb"
    pseudo_project = AltiumPrjPcb.create_minimal(name=resolved_input.stem)
    pseudo_project.filepath = pseudo_prj_path
    pseudo_project.add_document(resolved_input.name)

    schdocs = []
    for schdoc_path in sorted(
        [
            p
            for p in resolved_input.parent.iterdir()
            if p.is_file() and p.suffix.lower() == ".schdoc"
        ],
        key=lambda p: p.name.lower(),
    ):
        pseudo_project.add_document(schdoc_path.name)
        if not load_schematics:
            continue
        try:
            schdocs.append(AltiumSchDoc(schdoc_path))
        except Exception as exc:
            log.warning(
                "Skipping pseudo-project SchDoc load for %s: %s", schdoc_path.name, exc
            )

    design = AltiumDesign.from_pcbdoc(resolved_input)
    design.project = pseudo_project
    design.schdocs = schdocs
    options = NetlistOptions.from_prjpcb(pseudo_project)
    sheet_params: dict[str, str] = {}
    for schdoc in schdocs:
        try:
            sheet_params.update(schdoc.get_parameter_dict())
        except Exception:
            continue
    options.sheet_parameters = sheet_params
    design._options = options

    log.info(
        "Using pseudo project context for %s (schdocs=%d)",
        resolved_input.name,
        len(schdocs),
    )
    return design, "pcbdoc_pseudo_project"


def _load_design_from_prjpcb(
    input_file: Path,
    context_mode: str,
    *,
    load_schematics: bool = True,
) -> tuple["AltiumDesign", str]:
    from altium_monkey.altium_design import AltiumDesign

    if context_mode == "none":
        return _load_prjpcb_board_only_design(input_file), "prjpcb_board_only"
    if not load_schematics:
        return _load_prjpcb_board_only_design(input_file), "prjpcb_input"
    return AltiumDesign.from_prjpcb(input_file), "prjpcb_input"


def _load_prjpcb_board_only_design(input_file: Path) -> "AltiumDesign":
    """Load a project file without parsing schematic documents."""
    from altium_monkey.altium_design import AltiumDesign
    from altium_monkey.altium_netlist_options import NetlistOptions
    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    project = AltiumPrjPcb(input_file)
    return AltiumDesign(
        project=project,
        schdocs=[],
        _options=NetlistOptions.from_prjpcb(project),
    )


def iter_pcb_render_inputs(
    design: AltiumDesign,
    *,
    pcbdoc_selector: Path | str | None = None,
) -> list[CruncherPcbRenderInput]:
    """Resolve board render inputs from an AltiumDesign, each board's Fab
    context as ``design_board_context`` gives it."""
    pcb_paths = design.get_pcbdoc_paths(selector=pcbdoc_selector)
    if not pcb_paths:
        if design.project:
            raise ValueError(f"No PcbDoc found in project: {design.project.filepath}")
        raise ValueError("No standalone PcbDoc is loaded in this design")

    result: list[CruncherPcbRenderInput] = []
    for pcb_path in pcb_paths:
        context = design_board_context(design, pcb_path)
        result.append(
            CruncherPcbRenderInput(
                board_key=pcb_path.stem,
                pcb_path=pcb_path,
                pcbdoc=design.load_pcbdoc(selector=pcb_path),
                project_parameters=project_parameters(context),
                context=context,
            )
        )
    return result
