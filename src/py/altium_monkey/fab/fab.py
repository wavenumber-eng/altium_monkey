"""One board's Fab outputs and views: ``AltiumPcbDoc.fab()`` gives a ``Fab``.

A ``Fab`` holds the board's inputs, fixed when it is made
(``ContextOptions``): its project, parameters, variant, output moment, build
number and fonts, and the view options every output of the ``Fab`` shares.
Each output is a ``to_*`` call: it sets the geometry, copies and variant use
its output reads and takes that output's options (``GerberOptions``,
``NcDrillOptions``). ``view()`` gives the same views, for a lowering of the
caller's own (``ViewOptions``). The outputs and views of one ``Fab`` share
one draw of the board. ``to_pnp`` and ``to_bom`` write Altium's Pick and
Place file and PCB BOM (``PnpOptions``, ``BomOptions``); ``to_svg`` and
``to_layer_svgs`` draw the board as SVG images (``SvgOptions``);
``to_ipc2581`` writes its IPC-2581B document (``Ipc2581Options``).

Options are keywords, one generated definition each. An unknown keyword
raises ``TypeError`` and a value its definition rejects ``ValueError``.
Board content never raises: what the board cannot give is in the output's
diagnostics. ``AltiumPcbDoc.to_gerbers``, ``to_nc_drill``, ``to_pnp``,
``to_bom`` and ``to_ipc2581`` take the board's inputs and the output's
options together, as one call.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Unpack, cast

import msgspec
from msgspec import Struct

from altium_monkey.fab.output import FabFile, FabOutput
from altium_monkey.fab_view_contracts.generated import (
    BomOptions,
    ContextOptions,
    FabBomOptions,
    FabContextOptions,
    FabCopies,
    FabDiagnostic,
    FabGeometry,
    FabGerberOptions,
    FabIpc2581Options,
    FabNcDrillOptions,
    FabOdbppOptions,
    FabPanelOptions,
    FabPnpOptions,
    FabSvgOptions,
    FabVariantUse,
    FabViewRequestOptions,
    GerberOptions,
    Ipc2581Options,
    NcDrillOptions,
    OdbppOptions,
    PanelOptions,
    PnpOptions,
    SvgOptions,
    ViewRequestOptions,
)

if TYPE_CHECKING:
    from altium_monkey.fab.svg import SvgWriterOptions
    from altium_monkey.altium_installed_fonts import InstalledFonts
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.altium_pcblib import AltiumPcbFootprint
    from altium_monkey.fab.board_inputs import BoardInputs, BoardOptions
    from altium_monkey.fab.svg import SvgLayerImage
    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic
    from altium_monkey.fab.view.output_strings import PcbFabOutputStrings
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab.virtual import VirtualLayerOptions
    from altium_monkey.fab_view_contracts.generated import (
        FabBomRules,
        FabVariations,
    )

# The keywords of the board's inputs.
_CONTEXT_FIELDS = frozenset(FabContextOptions.__struct_fields__)
_BOARD_STEP = "s0"


# The keywords of ``Fab.view`` (``FabViewRequestOptions``).
ViewOptions = ViewRequestOptions
# A view's switches, which each ``to_*`` sets (``FabGeometry``, ``FabCopies``,
# ``FabVariantUse``).
Geometry = FabGeometry
Copies = FabCopies
VariantUse = FabVariantUse


class BoardGerberOptions(ContextOptions, GerberOptions, total=False):
    """The keywords of ``AltiumPcbDoc.to_gerbers``: the board's inputs
    (``ContextOptions``) and the Gerber options (``GerberOptions``)."""

    virtual_options: VirtualLayerOptions | None


class BoardNcDrillOptions(ContextOptions, NcDrillOptions, total=False):
    """The keywords of ``AltiumPcbDoc.to_nc_drill``: the board's inputs
    (``ContextOptions``) and the NC drill options (``NcDrillOptions``)."""


class BoardPnpOptions(ContextOptions, PnpOptions, total=False):
    """The keywords of ``AltiumPcbDoc.to_pnp``: the board's inputs
    (``ContextOptions``) and the Pick and Place options (``PnpOptions``)."""


class BoardBomOptions(ContextOptions, BomOptions, total=False):
    """The keywords of ``AltiumPcbDoc.to_bom``: the board's inputs
    (``ContextOptions``) and the BOM options (``BomOptions``)."""


class BoardIpc2581Options(ContextOptions, Ipc2581Options, total=False):
    """The keywords of ``AltiumPcbDoc.to_ipc2581``: the board's inputs
    (``ContextOptions``) and the IPC-2581 options (``Ipc2581Options``)."""

    virtual_options: VirtualLayerOptions | None


class BoardOdbppOptions(ContextOptions, OdbppOptions, total=False):
    """The keywords of ``AltiumPcbDoc.to_odbpp``: the board's inputs
    (``ContextOptions``) and the ODB++ options (``OdbppOptions``)."""

    virtual_options: VirtualLayerOptions | None


class BoardSvgOptions(ContextOptions, SvgOptions, total=False):
    """The keywords of ``AltiumPcbDoc.to_svg`` and ``to_layer_svgs``: the
    board's inputs (``ContextOptions``) and the SVG options
    (``SvgOptions``)."""

    virtual_options: VirtualLayerOptions | None


class FootprintSvgOptions(SvgOptions, total=False):
    """The keywords of ``AltiumPcbFootprint.to_svg`` and ``to_layer_svgs``:
    the SVG options (``SvgOptions``) and the project parameters its Texts'
    special strings read (``parameters``)."""

    parameters: dict[str, str]
    virtual_options: VirtualLayerOptions | None


class Fab:
    """One board's Fab outputs and views, with its inputs fixed
    (``AltiumPcbDoc.fab``)."""

    def __init__(
        self,
        document: AltiumPcbDoc,
        options: FabContextOptions | None = None,
        /,
        **context: Unpack[ContextOptions],
    ) -> None:
        if options is not None and context:
            raise TypeError(
                "pass either a FabContextOptions instance or keyword options, not both"
            )
        resolved = (
            options
            if options is not None
            else (
                decoded_options(context, FabContextOptions)
                if context
                else FabContextOptions()
            )
        )
        self._document = document
        self._options = resolved
        self._inputs = _board_inputs(document, self._options)

    @property
    def document(self) -> AltiumPcbDoc:
        """The board."""

        return self._document

    @property
    def context(self) -> FabContextOptions:
        """The board's inputs, as given."""

        return self._options

    @property
    def project(self) -> Path | None:
        """The PrjPcb the board is drawn with: the one named, else the one
        that lists the board's file; None without one (what finding it
        reported is in ``diagnostics``)."""

        return self._inputs.project

    @property
    def diagnostics(self) -> tuple[FabDiagnostic, ...]:
        """What finding the board's project reported: a project not found,
        several that list the board, one that cannot be read."""

        return tuple(_board_diagnostic(item) for item in self._inputs.diagnostics)

    def view(self, **options: Unpack[ViewRequestOptions]) -> FabView:
        """The board's view with these switches and view options
        (``ViewOptions``): by default saved geometry, a panel's copies
        flattened, the variant applied and its parameter variations by
        UniqueId."""

        request = decoded_options(options, FabViewRequestOptions)
        _drawn_inner_lands(request.unconnected_inner_lands)
        inputs = self._with(
            degenerate_strokes=request.degenerate_strokes,
            hidden_component_texts=request.hidden_component_texts,
            board_edge_rout_tool_nm=request.board_edge_rout_tool,
            outline_arcs=request.outline_arcs,
            merge_net_ties=request.merge_net_ties,
            edge_cutouts=request.edge_cutouts,
        )
        return _stage_view(
            inputs,
            self._document,
            geometry=request.geometry,
            copies=request.copies,
            variant=request.variant,
            variations=request.variations,
        )

    def to_gerbers(
        self,
        *,
        virtual_options: VirtualLayerOptions | None = None,
        **options: Unpack[GerberOptions],
    ) -> FabOutput:
        """The board's Gerber files as Altium's reference OutJob names
        them, one per file of its Gerber file set, in memory: plotted, a
        panel's copies flattened, the variant as for fabrication."""

        gerber = decoded_options(options, FabGerberOptions)
        _drawn_inner_lands(gerber.unconnected_inner_lands)
        inputs = self._with(degenerate_strokes=gerber.degenerate_strokes)
        return _gerber_output(
            inputs, self._document, gerber, virtual_options=virtual_options
        )

    def _gerber_view(
        self, geometry: FabGeometry = "plotted", **options: Unpack[GerberOptions]
    ) -> FabView:
        """The view ``to_gerbers`` lowers its files from with these options:
        plotted, a panel's copies flattened, the variant as for fabrication,
        each file's output-time strings drawn; with ``geometry="saved"``, the
        same view of saved geometry, whose strokes keep their centrelines
        (where a stroke of no length lies). A test seam: the command rows
        judge the view the files are lowered from."""

        gerber = decoded_options(options, FabGerberOptions)
        _drawn_inner_lands(gerber.unconnected_inner_lands)
        inputs = self._with(degenerate_strokes=gerber.degenerate_strokes)
        stem = gerber.stem if isinstance(gerber.stem, str) else inputs.pcbdoc.stem
        from altium_monkey.fab.gerber._plan import GerberFilePlan

        plan = GerberFilePlan.of(
            inputs, _gerber_view(inputs, self._document, {}), stem, gerber
        )
        return _stage_view(
            inputs,
            self._document,
            geometry=geometry,
            copies="flatten",
            variant="fabrication",
            output_strings=plan.output_strings(),
        )

    def to_nc_drill(self, **options: Unpack[NcDrillOptions]) -> FabOutput:
        """The board's NC drill set as Altium names its files, in memory:
        each drill pair's holes, the counterholes and the board-edge rout."""

        drill = decoded_options(options, FabNcDrillOptions)
        inputs = self._with(
            board_edge_rout=drill.board_edge_rout,
            board_edge_rout_tool_nm=drill.board_edge_rout_tool,
        )
        return _nc_drill_output(inputs, self._document, drill)

    def to_pnp(self, **options: Unpack[PnpOptions]) -> FabOutput:
        """The board's Pick and Place file as Altium writes it, in memory
        (``Pick Place for <board>.csv``): saved geometry, a panel's copies
        flattened, the variant applied and its parameter variations by
        designator, as Altium's Pick and Place takes them."""

        pnp = decoded_options(options, FabPnpOptions)
        return _pnp_output(self._inputs, self._document, pnp)

    def to_bom(self, **options: Unpack[BomOptions]) -> FabOutput:
        """The board's PCB BOM as Altium writes it from the PcbDoc, one
        row per part, in memory: saved geometry, a panel's copies
        flattened, the variant applied and its parameter variations by
        UniqueId, as Altium's PcbDoc BOM takes them."""

        bom = decoded_options(options, FabBomOptions)
        return _bom_output(self._inputs, self._document, bom)

    def to_svg(
        self,
        *,
        virtual_options: VirtualLayerOptions | None = None,
        **options: Unpack[SvgOptions],
    ) -> FabOutput:
        """The board as one SVG image (``board.svg``), in memory: plotted, a
        panel's copies flattened, the variant as for fabrication. Its layers
        are drawn bottom side first, so the top side shows on top, a plane as
        its copper; then the mechanical, keep-out and profile layers; then
        the holes, knocked out in white."""

        svg = decoded_options(options, FabSvgOptions)
        return _svg_board_output(
            self._svg_view(svg), svg, virtual_options=virtual_options
        )

    def to_layer_svgs(
        self,
        *,
        virtual_options: VirtualLayerOptions | None = None,
        **options: Unpack[SvgOptions],
    ) -> FabOutput:
        """One SVG image per layer key of the board's view
        (``<key>.svg``; a plane as its negative film, its copper as its
        ``PLANE<n>COPPER`` key), and its holes (``DRILLS.svg``), in memory,
        each in the board's frame: plotted, a panel's copies flattened, the
        variant as for fabrication."""

        svg = decoded_options(options, FabSvgOptions)
        return _layer_svgs_output(
            self._svg_view(svg), svg, virtual_options=virtual_options
        )

    def to_ipc2581(
        self,
        *,
        virtual_options: VirtualLayerOptions | None = None,
        **options: Unpack[Ipc2581Options],
    ) -> FabOutput:
        """The board's IPC-2581B document, one file (``<stem>.cvg``), in
        memory: saved geometry, a panel's copies as steps of their child
        boards, the variant as for fabrication. Its root step is named
        after the stem, as Altium names it."""

        ipc = decoded_options(options, FabIpc2581Options)
        inputs = self._with(
            degenerate_strokes=ipc.degenerate_strokes,
            outline_arcs=ipc.outline_arcs,
            merge_net_ties=ipc.merge_net_ties,
            edge_cutouts=ipc.edge_cutouts,
        )
        return _ipc2581_output(
            inputs, self._document, ipc, virtual_options=virtual_options
        )

    def to_odbpp(
        self,
        *,
        virtual_options: VirtualLayerOptions | None = None,
        **options: Unpack[OdbppOptions],
    ) -> FabOutput:
        """The board's ODB++Design v8.1u4 job, in memory: plotted geometry,
        a panel's copies as steps, the variant as for fabrication."""

        odbpp = decoded_options(options, FabOdbppOptions)
        _drawn_inner_lands(odbpp.unconnected_inner_lands)
        inputs = self._with(edge_cutouts="fold")
        return _odbpp_output(
            inputs, self._document, odbpp, virtual_options=virtual_options
        )

    def _svg_view(self, svg: FabSvgOptions) -> FabView:
        """The board's view as its SVG images read it, with their view
        options."""

        _single_annotations(svg)
        inputs = self._with(
            degenerate_strokes=svg.degenerate_strokes,
            hidden_component_texts=svg.hidden_component_texts,
        )
        return _gerber_view(inputs, self._document, {})

    def _assembly_view(
        self,
        variations: FabVariations,
        *,
        bom_rules: FabBomRules | None = None,
        panel: FabPanelOptions | None = None,
    ) -> FabView:
        """The board's view as Pick and Place (``designator``) or the BOM
        (``unique_id``) reads it, with ``bom_rules`` and ``panel`` over the
        inputs' where given: ``AltiumDesign.to_pnp`` and
        ``to_bom(use_pcb_data=True)``, and the rows that judge a panel's
        copies under the settings they give (Rust ``Fab::bom_view``)."""

        return _assembly_view(
            self._inputs, self._document, variations, bom_rules=bom_rules, panel=panel
        )

    def _with_installed_fonts(self, installed: InstalledFonts) -> Fab:
        """This board's Fab judging fonts by ``installed`` in place of the
        list its options give: a recorded list (``installed_fonts.a0``, a
        reference machine's), which the options cannot name."""

        fab = copy.copy(self)
        inputs = self._inputs
        fab._inputs = replace(
            inputs, options=replace(inputs.options, installed_fonts=installed)
        )
        return fab

    def _with_altium_code39_table(self) -> Fab:
        """This board's Fab drawing Code 39 barcodes with Altium's own
        character table, which the options cannot name: a test seam for the
        rows judged against Altium's outputs (Rust
        ``Fab::with_altium_code39_table``). Not an API."""

        fab = copy.copy(self)
        inputs = self._inputs
        fab._inputs = replace(
            inputs, options=replace(inputs.options, _altium_code39_table=True)
        )
        return fab

    def with_repour_polygons(self, repour: bool = True) -> Fab:
        """Return a ``Fab`` whose ``FabView`` and all downstream outputs
        (Gerber, ODB++, IPC-2581, PCB SVG, Toon) lower signal-layer polygons
        directly from semantic repour geometry rather than cached Regions6."""

        fab = copy.copy(self)
        inputs = self._inputs
        fab._inputs = replace(
            inputs, options=replace(inputs.options, repour_polygons=bool(repour))
        )
        return fab

    def _with(self, **view_options: object) -> BoardInputs:
        """The board's inputs with an output's view options."""

        inputs = self._inputs
        return replace(inputs, options=replace(inputs.options, **view_options))


def _stage_view(
    inputs: BoardInputs,
    document: AltiumPcbDoc,
    *,
    geometry: FabGeometry,
    copies: FabCopies,
    variant: FabVariantUse,
    variations: FabVariations = "unique_id",
    output_strings: Mapping[str, PcbFabOutputStrings] | None = None,
    bom_rules: FabBomRules | None = None,
    panel: FabPanelOptions | None = None,
) -> FabView:
    """A view of the board on the draw stage its draw options share
    (``draw_stage``), so a Fab's views and outputs draw the board once;
    ``bom_rules`` and ``panel`` are the output's own, else Altium's."""

    from altium_monkey.fab.view.draw_stage import draw_stage
    from altium_monkey.fab.view.queries import PcbFabViewContext, fab_view

    draw = draw_stage(
        document,
        inputs._draw_options(),
        compose_embedded_boards=copies == "flatten",
    )
    context = PcbFabViewContext(
        inputs=inputs,
        geometry=geometry,
        copies=copies,
        variant=variant,
        variations=variations,
        output_strings=output_strings or {},
        bom_rules=bom_rules,
        panel=panel,
    )
    return fab_view(draw, context)


def board_output(
    document: AltiumPcbDoc,
    output: Literal[
        "gerber", "nc_drill", "pnp", "bom", "ipc2581", "odbpp", "svg", "layer_svgs"
    ],
    options: Mapping[str, object],
) -> FabOutput:
    """One output of a board from the board's inputs and the output's
    options given together (``AltiumPcbDoc.to_gerbers``, ``to_nc_drill``,
    ``to_pnp``, ``to_bom``, ``to_ipc2581``, ``to_odbpp``, ``to_svg``,
    ``to_layer_svgs``)."""

    context = {
        name: value for name, value in options.items() if name in _CONTEXT_FIELDS
    }
    rest = {name: value for name, value in options.items() if name not in context}
    fab = Fab(document, decoded_options(context, FabContextOptions))
    outputs: dict[str, Callable[..., FabOutput]] = {
        "gerber": fab.to_gerbers,
        "nc_drill": fab.to_nc_drill,
        "pnp": fab.to_pnp,
        "bom": fab.to_bom,
        "ipc2581": fab.to_ipc2581,
        "odbpp": fab.to_odbpp,
        "svg": fab.to_svg,
        "layer_svgs": fab.to_layer_svgs,
    }
    return outputs[output](**rest)


def footprint_output(
    footprint: AltiumPcbFootprint,
    output: Literal["svg", "layer_svgs"],
    options: Mapping[str, object],
) -> FabOutput:
    """A PcbLib footprint's SVG images (``AltiumPcbFootprint.to_svg``,
    ``to_layer_svgs``), drawn from its footprint view (``footprint_view``),
    as ``Fab.to_svg`` and ``to_layer_svgs`` draw a board's."""

    from altium_monkey.fab.view.queries import footprint_view

    rest = dict(options)
    parameters = rest.pop("parameters", None)
    if parameters is not None:
        parameters = _parameters(parameters)
    virtual_options = cast(
        "VirtualLayerOptions | None", rest.pop("virtual_options", None)
    )
    svg = decoded_options(rest, FabSvgOptions)
    _single_annotations(svg)
    view = footprint_view(
        footprint,
        parameters=parameters,
        hidden_component_texts=svg.hidden_component_texts,
        degenerate_strokes=svg.degenerate_strokes,
    )
    if output == "svg":
        return _svg_board_output(view, svg, virtual_options=virtual_options)
    return _layer_svgs_output(view, svg, virtual_options=virtual_options)


def _parameters(value: object) -> dict[str, str]:
    """``parameters`` as names to values; ``ValueError`` for anything else."""

    try:
        return msgspec.convert(value, dict[str, str])
    except msgspec.ValidationError as error:
        raise ValueError(f"parameters: {error}") from error


def decoded_options[T: Struct](options: Mapping[str, object], kind: type[T]) -> T:
    """Keywords as their generated options model: ``TypeError`` for a
    keyword the model lacks, ``ValueError`` for a value it rejects."""

    unknown = sorted(set(options) - set(kind.__struct_fields__))
    if unknown:
        raise TypeError(f"{kind.__name__} has no option {unknown[0]!r}")
    try:
        return msgspec.convert(dict(options), kind)
    except msgspec.ValidationError as error:
        raise ValueError(f"{kind.__name__}: {error}") from error


def _single_annotations(svg: FabSvgOptions) -> None:
    """Raises ``ValueError`` where ``annotations`` names a kind twice."""

    kinds = [annotation.kind for annotation in svg.annotations]
    repeated = sorted({kind for kind in kinds if kinds.count(kind) > 1})
    if repeated:
        raise ValueError(
            f"FabSvgOptions.annotations names {', '.join(repeated)} more than once"
        )


def _drawn_inner_lands(choice: str) -> None:
    if choice != "draw":
        raise ValueError(
            "unconnected_inner_lands='omit' is not built yet: its rule waits "
            "for Altium's own outputs with and without the setting"
        )


def _board_inputs(document: AltiumPcbDoc, options: FabContextOptions) -> BoardInputs:
    """The board's inputs from its options: the project named, else the one
    that lists the board; the given parameters over the project's."""

    from altium_monkey.fab.board_inputs import BoardInputs, named_project, pcbdoc_board

    path = Path(document.filepath) if document.filepath is not None else None
    context = BoardInputs(
        path if path is not None else Path(),
        variant=_given(options.variant),
        application_build_number=_given(options.build_number),
        output_moment=_moment(options.moment),
        options=_view_options(options),
    )
    if isinstance(options.project, str):
        board = named_project(context, Path(options.project))
    elif path is not None:
        board = pcbdoc_board(path, context)
    else:
        board = context
    if options.parameters:
        board = replace(
            board,
            project_parameters=_over(board.project_parameters, options.parameters),
        )
    return board


def _view_options(options: FabContextOptions) -> BoardOptions:
    from altium_monkey.altium_installed_fonts import InstalledFonts
    from altium_monkey.fab.board_inputs import BoardOptions

    fonts = options.fonts
    return BoardOptions(
        mask_shapes_without_region=options.mask_shapes_without_region,
        backdrill_start_lands=options.backdrill_start_lands,
        keepout_texts=options.keepout_texts,
        omit_drilled_away_inner_lands=options.omit_drilled_away_inner_lands,
        embedded_board_project_parameters=options.embedded_board_project_parameters,
        font_policy=fonts.policy,
        installed_fonts=InstalledFonts.standard_windows()
        if fonts.standard_only
        else None,
        font_files=tuple(Path(name) for name in fonts.files),
        font_folders=tuple(Path(name) for name in fonts.folders),
    )


def _over(parameters: Mapping[str, str], given: Mapping[str, str]) -> dict[str, str]:
    """The project's parameters with each given one over the one of its
    name, names compared without case."""

    names = {name.lower() for name in given}
    kept = {
        name: value for name, value in parameters.items() if name.lower() not in names
    }
    return {**kept, **given}


def _given[T](value: T | msgspec.UnsetType) -> T | None:
    return None if isinstance(value, msgspec.UnsetType) else value


def _moment(text: str | msgspec.UnsetType) -> datetime | None:
    if isinstance(text, msgspec.UnsetType):
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError as error:
        raise ValueError(f"moment {text!r} is no ISO 8601 date and time") from error


def _board_diagnostic(item: PcbFabDiagnostic) -> FabDiagnostic:
    return FabDiagnostic(
        role="board",
        severity=item.severity,
        code=item.code,
        step=_BOARD_STEP,
        message=item.message,
    )


# The outputs, each lowered from a view of the board's draw.


def _gerber_output(
    inputs: BoardInputs,
    document: AltiumPcbDoc,
    options: FabGerberOptions,
    *,
    virtual_options: VirtualLayerOptions | None = None,
) -> FabOutput:
    """The board's Gerber files (``GerberFilePlan``), each lowered from the
    board's view (plotted, a panel's copies flattened, the variant as for
    fabrication) with its own output strings."""

    from altium_monkey.fab.gerber._plan import GerberFilePlan
    from altium_monkey.fab.gerber.view_board import view_gerbers

    stem = options.stem if isinstance(options.stem, str) else inputs.pcbdoc.stem
    # The plan reads the view's layer matrix, which no output strings
    # change; each file is then lowered from the view drawn with its strings.
    plan = GerberFilePlan.of(inputs, _gerber_view(inputs, document, {}), stem, options)
    view = _gerber_view(inputs, document, plan.output_strings())
    offset = (int(options.offset_nm[0]), int(options.offset_nm[1]))
    plan = plan.drawn_in(view)
    files = view_gerbers(
        view,
        plan.files,
        x2_attributes=options.x2_attributes,
        datum=options.datum,
        offset_nm=offset,
        decimal_digits=options.decimal_digits,
        output_set=_output_set(options),
        profile_cutouts=options.profile_cutouts,
        virtual_options=virtual_options,
    )
    return FabOutput(files, (), plan.omitted)


def _gerber_view(
    inputs: BoardInputs,
    document: AltiumPcbDoc,
    output_strings: Mapping[str, PcbFabOutputStrings],
) -> FabView:
    """The board's view as Gerber reads it: plotted, a panel's copies
    flattened, the variant as for fabrication."""

    return _stage_view(
        inputs,
        document,
        geometry="plotted",
        copies="flatten",
        variant="fabrication",
        output_strings=output_strings,
    )


# The layer roles a board's SVG image draws, as seen from its top: the
# sided ones bottom side first, then these over them.
_BOARD_SIDED_ROLES = frozenset(("conductor", "solder_mask", "paste", "silkscreen"))
_BOARD_OVER_ROLES = frozenset(("mechanical", "keepout", "profile"))
_DEFAULT_COLOUR = "#000000"
# The holes' image and entry in ``FabSvgOptions.layers``.
_HOLES = "DRILLS"


def _colour(svg: FabSvgOptions, key: str, colour: object) -> str:
    """A key's paint: the options' colour for it (resolving virtual aliases), else its layer's."""

    given = svg.layer_colours.get(key)
    if given is not None:
        return given
    if svg.layer_colours:
        from altium_monkey.fab.virtual import canonical_virtual_layer_key

        canonical = canonical_virtual_layer_key(key)
        if canonical is not None:
            for raw_key, value in svg.layer_colours.items():
                if canonical_virtual_layer_key(raw_key) == canonical:
                    return value
    return colour if isinstance(colour, str) else _DEFAULT_COLOUR


def _writer_options(
    svg: FabSvgOptions,
    colour: str = "black",
    frame: tuple[float, float, float, float] | None = None,
    virtual_options: VirtualLayerOptions | None = None,
) -> SvgWriterOptions:
    """The writer's options from the public ones (one definition), framed
    by ``frame`` where given."""

    from altium_monkey.fab.svg import SvgWriterOptions

    return SvgWriterOptions(
        frame_nm=frame,
        color=colour,
        scale=svg.scale,
        annotate=svg.metadata,
        mirror=svg.mirror,
        clip_holes=svg.clip_holes,
        clip_to_outline=svg.clip_to_outline,
        annotations=svg.annotations,
        virtual_options=virtual_options,
    )


def _asked_keys(view: FabView, svg: FabSvgOptions) -> tuple[str, ...] | None:
    """The keys ``layers`` names, in its order; None where it names none.
    Raises ``ValueError`` naming each key the view has no layer for
    (``DRILLS`` and virtual layer keys aside)."""

    if not isinstance(svg.layers, tuple):
        return None
    from altium_monkey.fab.virtual import is_virtual_layer_key, virtual_layer_spec

    known = {row.key for row in view.layers()} | {_HOLES}
    unknown = [
        key for key in svg.layers if key not in known and not is_virtual_layer_key(key)
    ]
    if unknown:
        raise ValueError(f"the view has no layer keys {', '.join(unknown)}")
    return tuple(
        virtual_layer_spec(key).key
        if key not in known and is_virtual_layer_key(key)
        else key
        for key in svg.layers
    )


def _svg_board_output(
    view: FabView,
    svg: FabSvgOptions,
    *,
    virtual_options: VirtualLayerOptions | None = None,
) -> FabOutput:
    from altium_monkey.fab.svg import write_svg_board

    layers, holes = _board_layers(view, svg)
    image = write_svg_board(
        view,
        layers,
        _writer_options(svg, virtual_options=virtual_options),
        holes,
    )
    return FabOutput([_svg_file("board.svg", image, None, "board")])


def _board_layers(
    view: FabView, svg: FabSvgOptions
) -> tuple[list[tuple[str, str]], str | None]:
    """board.svg's keys with their colours, in paint order, and the holes'
    paint (None where ``layers`` names the keys)."""

    from altium_monkey.fab.virtual import is_virtual_layer_key, virtual_layer_spec

    rows = {row.key: row for row in view.layers()}
    asked = _asked_keys(view, svg)
    holes: str | None = None
    if asked is None:
        ordered = list(rows.values())
        sided = [row for row in ordered if row.role in _BOARD_SIDED_ROLES]
        over = [row for row in ordered if row.role in _BOARD_OVER_ROLES]
        keys = [row.key for row in [*sided[::-1], *over]]
        holes = _colour(svg, _HOLES, "white")
    else:
        keys = list(asked)
    layers: list[tuple[str, str]] = []
    for key in keys:
        if key in rows:
            default_col: object = rows[key].colour
        elif is_virtual_layer_key(key):
            default_col = virtual_layer_spec(key).default_colour
        else:
            default_col = "white"
        layers.append((key, _colour(svg, key, default_col)))
    return layers, holes


def _layer_svgs_output(
    view: FabView,
    svg: FabSvgOptions,
    *,
    virtual_options: VirtualLayerOptions | None = None,
) -> FabOutput:
    from altium_monkey.fab.svg import svg_frame, write_svg, write_svg_holes
    from altium_monkey.fab.virtual import is_virtual_layer_key, virtual_layer_spec

    files: list[FabFile] = []
    rows = {row.key: row for row in view.layers()}
    asked = _asked_keys(view, svg)
    keys = (
        asked
        if asked is not None
        else (
            *(row.key for row in rows.values() if row.role != "dielectric"),
            _HOLES,
        )
    )
    # One frame for every image, so they overlay.
    frame = svg_frame(view, keys, _writer_options(svg, virtual_options=virtual_options))
    for key in keys:
        if key == _HOLES:
            options = _writer_options(
                svg, _colour(svg, _HOLES, None), frame, virtual_options=virtual_options
            )
            image = write_svg_holes(view, options)
            files.append(_svg_file(f"{_HOLES}.svg", image, None, "holes"))
            continue
        if key in rows:
            row = rows[key]
            default_col: object = row.colour
            role = row.role
        else:
            assert is_virtual_layer_key(key)
            spec = virtual_layer_spec(key)
            default_col = spec.default_colour
            role = spec.role
        options = _writer_options(
            svg,
            _colour(svg, key, default_col),
            frame,
            virtual_options=virtual_options,
        )
        image = write_svg(view, key, options)
        files.append(_svg_file(f"{key}.svg", image, key, role))
    return FabOutput(files)


def _svg_file(name: str, image: SvgLayerImage, key: str | None, role: str) -> FabFile:
    return FabFile(
        name=name,
        # codec: SVG image data is UTF-8 XML
        data=image.text.encode("utf-8"),
        key=key,
        role=role,
        count=image.written,
        diagnostics=(
            *(cast(FabDiagnostic, item) for item in image.diagnostics),
            *image.virtual_diagnostics,
        ),
    )


def _ipc2581_output(
    inputs: BoardInputs,
    document: AltiumPcbDoc,
    options: FabIpc2581Options,
    *,
    virtual_options: VirtualLayerOptions | None = None,
) -> FabOutput:
    """The board's IPC-2581B file (``ipc2581.lowering``), lowered from its
    view as IPC-2581 reads it: saved, a panel's copies as steps, the
    variant as for fabrication, every key drawn with IPC-2581's output-time
    strings; its flattened view states the copies a step repeat cannot."""

    from altium_monkey.fab.ipc2581.format_geometry import _xsd_datetime
    from altium_monkey.fab.ipc2581.lowering import WriterOptions, lower_ipc2581

    stem = options.stem if isinstance(options.stem, str) else inputs.pcbdoc.stem
    # The view's keys come from its layer matrix, which no strings change;
    # each key is then drawn with IPC-2581's strings.
    keys = _ipc2581_view(inputs, document, options, "steps", {}).layers()
    strings = inputs.ipc2581_output_strings()
    by_key = {row.key: strings for row in keys}
    view = _ipc2581_view(inputs, document, options, "steps", by_key)
    doc_layers = (
        options.document_layers if isinstance(options.document_layers, tuple) else None
    )
    virt_layers = (
        options.virtual_layers if isinstance(options.virtual_layers, tuple) else ()
    )
    writer = WriterOptions(
        stem,
        _xsd_datetime(_creation_date(options.creation_date)),
        options.negative_standoffs,
        bom=options.bom_rules.bom,
        populate=options.bom_rules.populate,
        document_layers=doc_layers,
        virtual_layers=virt_layers,
        virtual_options=virtual_options,
    )
    result = lower_ipc2581(
        view,
        writer,
        lambda: _ipc2581_view(inputs, document, options, "flatten", by_key),
    )
    failed = any(item.severity == "error" for item in result.diagnostics)
    file = FabFile(
        name=f"{stem}.cvg",
        data=result.data,
        role="ipc2581",
        status="partial" if failed else "written",
        count=result.count,
        diagnostics=result.diagnostics,
    )
    return FabOutput([file])


def _odbpp_output(
    inputs: BoardInputs,
    document: AltiumPcbDoc,
    options: FabOdbppOptions,
    *,
    virtual_options: VirtualLayerOptions | None = None,
) -> FabOutput:
    """The board's ODB++Design v8.1u4 output lowered from its plotted Fab view."""

    from altium_monkey.fab.odbpp import write_odbpp

    view = _stage_view(
        inputs,
        document,
        geometry="plotted",
        copies="steps",
        variant="fabrication",
    )
    return write_odbpp(
        view, options, stem=inputs.pcbdoc.stem, virtual_options=virtual_options
    )


def _ipc2581_view(
    inputs: BoardInputs,
    document: AltiumPcbDoc,
    options: FabIpc2581Options,
    copies: FabCopies,
    output_strings: Mapping[str, PcbFabOutputStrings],
) -> FabView:
    return _stage_view(
        inputs,
        document,
        geometry="saved",
        copies=copies,
        variant="fabrication",
        output_strings=output_strings,
        bom_rules=options.bom_rules,
        panel=options.panel,
    )


def _creation_date(text: str | msgspec.UnsetType) -> datetime:
    """A document's creation date: the given one, which needs its time
    zone, else now."""

    if isinstance(text, msgspec.UnsetType):
        return datetime.now(UTC)
    try:
        written = datetime.fromisoformat(text)
    except ValueError as error:
        raise ValueError(f"creation_date {text!r} is no ISO 8601 date") from error
    if written.tzinfo is None:
        raise ValueError(f"creation_date {text!r} needs its time zone")
    return written


def _output_set(options: FabGerberOptions) -> tuple[str, datetime]:
    ident = options.same_coordinates
    date = options.creation_date
    written = datetime.now(UTC)
    if isinstance(date, str):
        written = datetime.fromisoformat(date)
        if written.tzinfo is None:
            raise ValueError(f"creation_date {date!r} needs its time zone")
    return (ident if isinstance(ident, str) else str(uuid.uuid4()), written)


def _nc_drill_output(
    inputs: BoardInputs, document: AltiumPcbDoc, options: FabNcDrillOptions
) -> FabOutput:
    """The board's NC drill set, named after the board, lowered from the
    board's view (plotted, a panel's copies flattened, the variant as for
    fabrication, as Gerber reads it)."""

    from altium_monkey.fab.drill.board import nc_drill_files

    view = _gerber_view(inputs, document, {})
    stem = options.stem if isinstance(options.stem, str) else inputs.pcbdoc.stem
    files, diagnostics = nc_drill_files(view, options, stem)
    return FabOutput(files, diagnostics)


def _pnp_output(
    inputs: BoardInputs, document: AltiumPcbDoc, options: FabPnpOptions
) -> FabOutput:
    """The board's Pick and Place file (``pick_place``), lowered from the
    board's view as Pick and Place reads it."""

    from altium_monkey.fab.pick_place import (
        pick_place_components,
        pick_place_csv,
        pick_place_file_name,
    )

    view = _assembly_view(inputs, document, "designator", panel=options.panel)
    name = pick_place_file_name(inputs.pcbdoc.stem, inputs.variant)
    components = pick_place_components(view)
    data = pick_place_csv(view, components, name=name, units=options.units)
    diagnostics = view._placed_component_diagnostics()
    return FabOutput(
        [_assembly_file(name, data, "pick_place", len(components), diagnostics)]
    )


def _bom_output(
    inputs: BoardInputs, document: AltiumPcbDoc, options: FabBomOptions
) -> FabOutput:
    """The board's PCB BOM (``pcb_bom``), lowered from the board's view
    as the PcbDoc BOM reads it."""

    from altium_monkey.fab.pcb_bom import pcb_bom_csv, pcb_bom_file_name, pcb_bom_rows

    view = _assembly_view(
        inputs, document, "unique_id", bom_rules=options.bom_rules, panel=options.panel
    )
    name = pcb_bom_file_name(inputs.pcbdoc.stem, inputs.variant)
    rows = pcb_bom_rows(view)
    diagnostics = (*view.diagnostics("components"), *view.diagnostics("bom"))
    return FabOutput(
        [_assembly_file(name, pcb_bom_csv(rows), "bom", len(rows), diagnostics)]
    )


def _assembly_view(
    inputs: BoardInputs,
    document: AltiumPcbDoc,
    variations: FabVariations,
    *,
    bom_rules: FabBomRules | None = None,
    panel: FabPanelOptions | None = None,
) -> FabView:
    """The board's view as Pick and Place and the BOM read it: saved, a
    panel's copies flattened, the variant applied; ``bom_rules`` and
    ``panel`` the output's own, else Altium's."""

    return _stage_view(
        inputs,
        document,
        geometry="saved",
        copies="flatten",
        variant="applied",
        variations=variations,
        bom_rules=bom_rules,
        panel=panel,
    )


def _assembly_file(
    name: str,
    data: bytes,
    role: str,
    count: int,
    diagnostics: tuple[FabDiagnostic, ...],
) -> FabFile:
    return FabFile(
        name=name,
        data=data,
        role=role,
        status="written" if count else "empty",
        count=count,
        diagnostics=diagnostics,
        encoding="cp1252",
    )


__all__ = [
    "BoardBomOptions",
    "BoardGerberOptions",
    "BoardIpc2581Options",
    "BoardNcDrillOptions",
    "BoardOdbppOptions",
    "BoardPnpOptions",
    "BoardSvgOptions",
    "BomOptions",
    "ContextOptions",
    "Copies",
    "Fab",
    "FabOdbppOptions",
    "FabPanelOptions",
    "FootprintSvgOptions",
    "Geometry",
    "GerberOptions",
    "Ipc2581Options",
    "NcDrillOptions",
    "OdbppOptions",
    "PanelOptions",
    "PnpOptions",
    "VariantUse",
    "ViewOptions",
    "board_output",
    "decoded_options",
    "footprint_output",
]
