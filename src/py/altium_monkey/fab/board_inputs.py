"""A board's inputs as Altium's output job has them (Rust ``board_inputs``).

Altium writes a board's outputs from its project: the project's parameters
resolve the board's special strings, the output job's variant selects what
is fitted, and some strings resolve only when the output is written
(``PcbFabOutputStrings``). ``BoardInputs`` holds them for one board, with
its ``BoardOptions``, as ``Fab`` builds them from its context options. A
PcbDoc given alone finds the PrjPcb that lists it (``find_board_project``,
public); with none, it is drawn without project parameters, with a warning.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from altium_monkey.altium_installed_fonts import InstalledFonts
from altium_monkey.altium_text_to_polygon import FontPolicy
from altium_monkey.fab.view.draw_stage import PcbFabDrawOptions
from altium_monkey.fab.view.output_strings import PcbFabOutputStrings
from altium_monkey.fab.view.pcb_fab_view import (
    BackdrillStartLands,
    DegenerateStrokes,
    KeepoutTexts,
    MaskShapesWithoutRegion,
    PcbFabDiagnostic,
)

if TYPE_CHECKING:
    from altium_monkey.fab_view_contracts.generated import (
        FabDrawOrOmit,
        FabEdgeCutouts,
        FabEmbeddedBoardProjectParameters,
        FabOutlineArcs,
    )

PRJPCB_SUFFIX = ".prjpcb"
# What Altium's Gerber writes for `.Printout_Name` on a solder mask film,
# whatever the board names the layer; every other film prints its layer's
# name.
_SOLDER_MASK_PRINTOUT_NAMES = {
    "TOPSOLDER": "Top Solder Mask",
    "BOTTOMSOLDER": "Bottom Solder Mask",
}
# The project parameter `.Application_BuildNumber` resolves from.
APPLICATION_BUILD_NUMBER = "Application_BuildNumber"
# The special string Altium draws as the output's variant.
_VARIANT_NAME = "VariantName"


@dataclass(frozen=True)
class BoardOptions:
    """How the Fab view draws where Altium Monkey's documented defaults and
    Altium's own outputs differ, and the fonts it draws TrueType text with.

    The defaults are Altium Monkey's (the output differences register,
    AOD-xxx entries): ``mask_shapes_without_region="draw"`` (AOD-008),
    ``backdrill_start_lands="draw"`` (AOD-014), ``keepout_texts="omit"``
    (AOD-042) and ``omit_drilled_away_inner_lands=False``; each is
    described on ``PcbFabView``. ``"omit"``, ``"omit"`` and ``"draw"``
    reproduce Altium's outputs.

    ``font_policy`` is Altium's rule (``"altium"``) or the opt-in
    ``"embedded_first"``. ``installed_fonts`` is the list Altium's rule
    counts as installed (None: this machine's), with ``font_files`` and
    ``font_folders`` added to it.

    ``board_edge_rout`` states the board-edge rout of the NC drill's view
    (``step.rout``), round the profile with a tool of
    ``board_edge_rout_tool_nm`` (Altium's OutJob default, 200 mil), as
    Altium's ``GenerateBoardEdgeRout`` and ``BoardEdgeRoutToolDia`` do.

    ``degenerate_strokes`` is what becomes of a stroke whose centreline is
    one point (a zero-length line, a zero-radius arc, such as the default
    stroke font's i and j dots) in the Gerber and SVG views: ``"draw"``, the
    default, states a dot as the disk it covers; ``"omit"`` leaves every
    such stroke out, as Altium's Gerber does. IPC-2581, ODB++ and custom
    views keep the stroke.

    ``unconnected_inner_lands`` is what becomes of an inner-layer land with
    no connection: ``"draw"``, the only value drawn for now, as Altium's
    Gerber draws it without ``IncludeUnconnectedMidLayerPads``; ``"omit"``
    waits for Altium's references and is refused.

    ``hidden_component_texts`` is what becomes of a component's designator
    or comment hidden by its NAMEON or COMMENTON: ``"omit"``, the default,
    leaves it out, as Altium's outputs do; ``"draw"`` draws it (the SVG's
    choice).

    ``outline_arcs`` is how a slot's IPC-2581 cavity outline is stated:
    ``"exact"``, the default, by its true arcs; ``"altium_chords"``, by
    Altium's chords (``FabHole.cavity``). ``merge_net_ties`` merges the nets
    each net tie joins (``FabNet.merged``), Altium's MergeNetTieNets.
    ``edge_cutouts`` is how ``profile()`` states a cutout touching the
    board's outline or lying outside it: ``"saved"``, the default, as the
    board saves it; ``"fold"``, one touching the outline a notch of the
    outer ring and one outside the board left out (AOD-071); ``"drop"``,
    both left out, as Altium's IPC-2581 writes them.

    ``_altium_code39_table`` is a private test hook, not a user option:
    Code 39 text draws through Altium's own table, for comparing with
    Altium's outputs (``PcbFabView``).
    """

    mask_shapes_without_region: MaskShapesWithoutRegion = "draw"
    backdrill_start_lands: BackdrillStartLands = "draw"
    keepout_texts: KeepoutTexts = "omit"
    omit_drilled_away_inner_lands: bool = False
    embedded_board_project_parameters: FabEmbeddedBoardProjectParameters = (
        "owning_project"
    )
    font_policy: FontPolicy = "altium"
    installed_fonts: InstalledFonts | None = None
    font_files: tuple[Path, ...] = ()
    font_folders: tuple[Path, ...] = ()
    board_edge_rout: bool = True
    board_edge_rout_tool_nm: int = 5_080_000
    degenerate_strokes: DegenerateStrokes = "draw"
    unconnected_inner_lands: FabDrawOrOmit = "draw"
    hidden_component_texts: FabDrawOrOmit = "omit"
    outline_arcs: FabOutlineArcs = "exact"
    merge_net_ties: bool = False
    edge_cutouts: FabEdgeCutouts = "saved"
    _altium_code39_table: bool = False
    repour_polygons: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "font_files", tuple(map(Path, self.font_files)))
        object.__setattr__(self, "font_folders", tuple(map(Path, self.font_folders)))
        if self.board_edge_rout_tool_nm <= 0:
            raise ValueError("board_edge_rout_tool_nm must be positive")
        if self.degenerate_strokes not in ("draw", "omit"):
            raise ValueError("degenerate_strokes must be draw or omit")
        if self.hidden_component_texts not in ("draw", "omit"):
            raise ValueError("hidden_component_texts must be draw or omit")
        if self.outline_arcs not in ("exact", "altium_chords"):
            raise ValueError("outline_arcs must be exact or altium_chords")
        if self.edge_cutouts not in ("saved", "fold", "drop"):
            raise ValueError("edge_cutouts must be saved, fold or drop")
        if self.embedded_board_project_parameters not in (
            "owning_project",
            "inherit_panel",
            "none",
        ):
            raise ValueError(
                "embedded_board_project_parameters must be "
                "owning_project, inherit_panel, or none"
            )
        if self.unconnected_inner_lands != "draw":
            raise ValueError(
                "unconnected_inner_lands must be draw: omit waits for Altium's references"
            )


@dataclass(frozen=True)
class PcbFabProjectLookup:
    """The projects that list a board in the nearest folder that has one.

    ``projects`` are by name; ``project`` is the first, the one used.
    ``diagnostics`` are the lookup's warnings: ``project_not_found``,
    ``project_ambiguous`` and ``project_unreadable``.
    """

    pcbdoc: Path
    projects: tuple[Path, ...] = ()
    diagnostics: tuple[PcbFabDiagnostic, ...] = ()

    @property
    def project(self) -> Path | None:
        """The project the board is drawn with, or None."""

        return self.projects[0] if self.projects else None


def _path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _listed_projects(
    folder: Path, wanted: str
) -> tuple[list[Path], list[PcbFabDiagnostic]]:
    """The folder's own PrjPcbs that list the board, by name, and a warning
    for each one that cannot be read."""

    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    try:
        candidates = sorted(
            (
                path
                for path in folder.iterdir()
                if path.suffix.lower() == PRJPCB_SUFFIX and path.is_file()
            ),
            key=lambda path: (path.name.lower(), path.name),
        )
    except OSError:
        return [], []
    listed: list[Path] = []
    skipped: list[PcbFabDiagnostic] = []
    for candidate in candidates:
        try:
            boards = AltiumPrjPcb(candidate).get_pcbdoc_paths()
        except Exception as error:  # noqa: BLE001 - a bad project costs itself
            skipped.append(
                PcbFabDiagnostic(
                    "project_unreadable",
                    "warning",
                    f"{candidate} could not be read and is not looked in for "
                    f"the board: {type(error).__name__}: {error}",
                )
            )
            continue
        if any(_path_key(board) == wanted for board in boards):
            listed.append(candidate.resolve())
    return listed, skipped


def find_board_project(pcbdoc: str | os.PathLike[str]) -> PcbFabProjectLookup:
    """The PrjPcb that lists a board, as Altium links a board to its project.

    The board's own folder, then each folder above it: in each, the folder's
    own ``.PrjPcb`` files (not its subfolders) whose documents name the
    board, by name. The first folder with one ends the search. Several in
    that folder give ``project_ambiguous`` and the first by name is used;
    none anywhere gives ``project_not_found``: the board is drawn without
    project parameters, and the special strings they would resolve are
    drawn as written. A project that cannot be read is skipped with
    ``project_unreadable``; one found whose parameters then cannot be read
    gives it too, and the board is drawn without them.
    """

    board = Path(pcbdoc).resolve()
    wanted = _path_key(board)
    diagnostics: list[PcbFabDiagnostic] = []
    for folder in board.parents:
        listed, skipped = _listed_projects(folder, wanted)
        diagnostics += skipped
        if not listed:
            continue
        if len(listed) > 1:
            names = ", ".join(path.name for path in listed)
            diagnostics.append(
                PcbFabDiagnostic(
                    "project_ambiguous",
                    "warning",
                    f"{len(listed)} projects in {folder} list {board.name} "
                    f"({names}); its project parameters are those of "
                    f"{listed[0].name}, the first by name",
                )
            )
        return PcbFabProjectLookup(board, tuple(listed), tuple(diagnostics))
    diagnostics.append(
        PcbFabDiagnostic(
            "project_not_found",
            "warning",
            f"no .PrjPcb beside {board.name} or in a folder above it lists the "
            "board: it is drawn without project parameters, and the special "
            "strings they would resolve are drawn as written",
        )
    )
    return PcbFabProjectLookup(board, (), tuple(diagnostics))


def _frozen(parameters: Mapping[str, str]) -> Mapping[str, str]:
    return MappingProxyType(dict(parameters))


@dataclass(frozen=True)
class BoardInputs:
    """One board with what Altium's output job knows of it.

    - ``project`` and ``project_parameters``: the PrjPcb the board is drawn
      with and its parameters (``AltiumPrjPcb.parameters``); None and empty
      for a board no project lists.
    - ``variant``: the output's variant by name, or None for Altium's
      ``[No Variations]``. The view's components take its fitted states
      and parameters, except a fabrication output's under a variant that
      does not allow fabrication outputs, which Altium draws as for no
      variant; a name the project does not define warns ``variant_unknown``.
    - ``application_build_number``: what ``.Application_BuildNumber`` draws,
      the build of the application writing the output (Altium writes its
      own); None draws it as written, with an info. A project parameter of
      that name comes first.
    - ``output_moment``: the local time the outputs are written, which
      ``.Print_Date`` and ``.Print_Time`` draw on every layer, whether an
      output request names it or not (``default_output_strings``); None
      draws them as written.
    - ``options``: how the view draws (``BoardOptions``).
    - ``diagnostics``: the project lookup's warnings (``find_board_project``).

    An output's BOM rules and panel settings are its view's context's
    (``PcbFabViewContext``), not the board's.
    """

    pcbdoc: Path
    project: Path | None = None
    project_parameters: Mapping[str, str] = field(
        default_factory=lambda: MappingProxyType({})
    )
    variant: str | None = None
    application_build_number: str | None = None
    output_moment: datetime | None = None
    options: BoardOptions = field(default_factory=BoardOptions)
    diagnostics: tuple[PcbFabDiagnostic, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "pcbdoc", Path(self.pcbdoc))
        if self.project is not None:
            object.__setattr__(self, "project", Path(self.project))
        object.__setattr__(self, "project_parameters", _frozen(self.project_parameters))
        object.__setattr__(self, "diagnostics", tuple(self.diagnostics))

    def special_string_parameters(self) -> dict[str, str]:
        """What the board's special strings resolve from: the project's
        parameters, ``Application_BuildNumber`` when the project names none,
        and ``VariantName`` as the variant when it allows fabrication outputs
        and the project names none (names matched without case). The view
        draws Texts only for fabrication outputs, which Altium draws as for
        no variant (``[No Variations]``) under a variant that does not allow
        them."""

        parameters = dict(self.project_parameters)
        build = self.application_build_number
        names = {name.lower() for name in parameters}
        if build is not None and APPLICATION_BUILD_NUMBER.lower() not in names:
            parameters[APPLICATION_BUILD_NUMBER] = build
        if (
            self.variant is not None
            and _VARIANT_NAME.lower() not in names
            and self._variant_allows_fabrication()
        ):
            parameters[_VARIANT_NAME] = self.variant
        return parameters

    def _variant_allows_fabrication(self) -> bool:
        """Whether the project defines the variant and it allows fabrication
        outputs (its AllowFabrication)."""

        if self.project is None or self.variant is None:
            return False
        from altium_monkey.altium_prjpcb import AltiumPrjPcb

        try:
            data = AltiumPrjPcb(self.project).variants.get(self.variant)
        except Exception:  # noqa: BLE001 - the board is still drawn
            return False
        return bool(data is not None and data.get("allow_fabrication", False))

    def _draw_options(self) -> PcbFabDrawOptions:
        """What the board's view draws with: these inputs' special-string
        parameters, output moment and view options."""

        options = self.options
        return PcbFabDrawOptions(
            project_parameters=tuple(self.special_string_parameters().items()),
            project_path=self.project,
            embedded_board_project_parameters=options.embedded_board_project_parameters,
            omit_drilled_away_inner_lands=options.omit_drilled_away_inner_lands,
            mask_shapes_without_region=options.mask_shapes_without_region,
            backdrill_start_lands=options.backdrill_start_lands,
            keepout_texts=options.keepout_texts,
            font_policy=options.font_policy,
            installed_fonts=options.installed_fonts,
            font_files=options.font_files,
            font_folders=options.font_folders,
            default_output_strings=self.default_output_strings(),
            altium_code39_table=options._altium_code39_table,
        )

    def default_output_strings(self) -> PcbFabOutputStrings | None:
        """What a layer drawn without an output request's strings draws for
        the special strings Altium resolves at output: ``output_moment``'s
        ``.Print_Date`` and ``.Print_Time`` (``PcbFabOutputStrings.of_moment``),
        the others as written; None without a moment. ``view`` gives them
        to the draw (``PcbFabView(default_output_strings=...)``), so every
        output drawn from it is dated."""

        if self.output_moment is None:
            return None
        return PcbFabOutputStrings.of_moment(self.output_moment)

    def gerber_output_strings(
        self, file_name: str, layer_name: str, layer_token: str | None = None
    ) -> PcbFabOutputStrings:
        """The strings a Gerber file resolves at output: its own file name,
        its printout name, ``output_moment`` and full scale
        (``PcbFabOutputStrings.gerber``). The printout name is the layer's
        display name, ``layer_name``, but "Top Solder Mask" and "Bottom
        Solder Mask" on the solder mask films, as Altium writes them
        whatever the layer is named; ``layer_token`` names the file's layer
        (``TOPSOLDER``, or a numbered film's key such as ``TOPSOLDER1``)."""

        token = (layer_token or "").rstrip("0123456789")
        printout = _SOLDER_MASK_PRINTOUT_NAMES.get(token, layer_name)
        return PcbFabOutputStrings.gerber(file_name, printout, self.output_moment)

    def ipc2581_output_strings(self) -> PcbFabOutputStrings:
        """The strings an IPC-2581 file resolves at output
        (``PcbFabOutputStrings.ipc2581``)."""

        return PcbFabOutputStrings.ipc2581(self.output_moment)


def pcbdoc_board(pcbdoc: Path, context: BoardInputs) -> BoardInputs:
    """A PcbDoc given alone, with the project that lists it. A found project
    whose parameters cannot be read gives ``project_unreadable``, and the
    board is drawn without them."""

    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    lookup = find_board_project(pcbdoc)
    project = lookup.project
    diagnostics = list(lookup.diagnostics)
    parameters: Mapping[str, str] = {}
    if project is not None:
        try:
            parameters = AltiumPrjPcb(project).parameters
        except Exception as error:  # noqa: BLE001 - the board is still drawn
            diagnostics.append(
                PcbFabDiagnostic(
                    "project_unreadable",
                    "warning",
                    f"{project}: {type(error).__name__}: {error}; the board is "
                    "drawn without its project parameters",
                )
            )
    return replace(
        context,
        pcbdoc=lookup.pcbdoc,
        project=project,
        project_parameters=_frozen(parameters),
        diagnostics=tuple(diagnostics),
    )


def named_project(context: BoardInputs, project: Path) -> BoardInputs:
    """The board with the project named, its parameters read; one that
    cannot be read gives ``project_unreadable`` and none (Rust
    ``named_project``)."""

    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    parameters: Mapping[str, str] = {}
    notes: tuple[PcbFabDiagnostic, ...] = ()
    try:
        parameters = AltiumPrjPcb(project).parameters
    except Exception as error:  # noqa: BLE001 - the board is still drawn
        notes = (
            PcbFabDiagnostic(
                "project_unreadable",
                "warning",
                f"{project}: {type(error).__name__}: {error}; the board is "
                "drawn without its project parameters",
            ),
        )
    return replace(
        context,
        project=project,
        project_parameters=_frozen(parameters),
        diagnostics=notes,
    )


def _project_lists_board(project: Path, board: Path) -> bool:
    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    wanted = _path_key(board)
    try:
        listed = AltiumPrjPcb(project).get_pcbdoc_paths()
    except Exception:  # noqa: BLE001 - unreadable project lists no boards
        return False
    return any(_path_key(item) == wanted for item in listed)


def child_project_parameters(
    child_pcbdoc: Path,
    *,
    panel_project: Path | None,
    panel_parameters: tuple[tuple[str, str], ...],
    policy: str = "owning_project",
) -> tuple[tuple[str, str], ...] | None:
    """Resolve an embedded child board's special-string project parameters.

    - ``"none"``: suppress project parameters on embedded child boards.
    - ``"inherit_panel"``: propagate the panel's resolved project parameters.
    - ``"owning_project"`` (default, matching Altium): if the panel's project
      lists the child board, inherit the panel's resolved project parameters
      (including explicit caller overrides); otherwise use the project that
      lists the child board on disk, or none for a free child board.
    """
    if policy == "none":
        return None
    if policy == "inherit_panel":
        return panel_parameters or None
    child = child_pcbdoc.resolve()
    if panel_project is not None and _project_lists_board(panel_project, child):
        return panel_parameters or None
    lookup = find_board_project(child)
    if lookup.project is None:
        return None
    if panel_project is not None and _path_key(lookup.project) == _path_key(
        panel_project
    ):
        return panel_parameters or None
    from altium_monkey.altium_prjpcb import AltiumPrjPcb

    try:
        params = AltiumPrjPcb(lookup.project).parameters
    except Exception:  # noqa: BLE001 - unreadable project yields no parameters
        return None
    return tuple((str(k), str(v)) for k, v in params.items()) or None


__all__ = [
    "BoardInputs",
    "BoardOptions",
    "PcbFabProjectLookup",
    "find_board_project",
    "named_project",
    "pcbdoc_board",
]
