"""The Fab view's shared draw stage: one ``PcbFabView`` per document revision
and draw options.

A ``PcbFabView`` draws a board's layers and caches what it drew. Views of
one document that draw alike share one: ``draw_stage`` hands out the view
for a document and its draw options (``PcbFabDrawOptions``), and builds it
on first use. A panel's copies of a child board
and the child's own view share the child's, so each child is drawn once.

A stage is kept while a reader holds it. A document marked modified since
(``AltiumPcbDoc.mark_modified``) gets a new stage; one still held keeps its
bound revision and refuses a changed board, as any view does. A view built
directly (``PcbFabView(...)``), or for a footprint, is its own and never
handed out.
"""

from __future__ import annotations

import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary

from altium_monkey.altium_installed_fonts import InstalledFonts
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.altium_text_to_polygon import FontPolicy
from altium_monkey.fab.view.output_strings import PcbFabOutputStrings

if TYPE_CHECKING:
    from altium_monkey.fab.view.pcb_fab_view import (
        BackdrillStartLands,
        KeepoutTexts,
        MaskShapesWithoutRegion,
        PcbFabView,
    )
    from altium_monkey.fab_view_contracts.generated import (
        FabEmbeddedBoardProjectParameters,
    )


@dataclass(frozen=True)
class PcbFabDrawOptions:
    """What a draw stage draws with: the options of ``PcbFabView``, each as
    it describes it. Views whose draw options are equal draw alike, so they
    share one stage. ``project_parameters`` None draws with none, as a
    panel's child board is drawn."""

    project_parameters: tuple[tuple[str, str], ...] | None = None
    project_path: Path | None = None
    embedded_board_project_parameters: FabEmbeddedBoardProjectParameters = (
        "owning_project"
    )
    forbidden_special_strings: tuple[str, ...] = ()
    omit_drilled_away_inner_lands: bool = False
    mask_shapes_without_region: MaskShapesWithoutRegion = "draw"
    backdrill_start_lands: BackdrillStartLands = "draw"
    keepout_texts: KeepoutTexts = "omit"
    font_policy: FontPolicy = "altium"
    installed_fonts: InstalledFonts | None = None
    font_files: tuple[Path, ...] = ()
    font_folders: tuple[Path, ...] = ()
    default_output_strings: PcbFabOutputStrings | None = None
    altium_code39_table: bool = False

    def view(self, document: AltiumPcbDoc) -> PcbFabView:
        """A new view of ``document`` drawn with these options."""

        from altium_monkey.fab.view.pcb_fab_view import PcbFabView

        parameters = self.project_parameters
        return PcbFabView(
            document,
            project_parameters=None if parameters is None else dict(parameters),
            project_path=self.project_path,
            embedded_board_project_parameters=self.embedded_board_project_parameters,
            forbidden_special_strings=self.forbidden_special_strings,
            omit_drilled_away_inner_lands=self.omit_drilled_away_inner_lands,
            mask_shapes_without_region=self.mask_shapes_without_region,
            backdrill_start_lands=self.backdrill_start_lands,
            keepout_texts=self.keepout_texts,
            font_policy=self.font_policy,
            installed_fonts=self.installed_fonts,
            font_files=self.font_files,
            font_folders=self.font_folders,
            default_output_strings=self.default_output_strings,
            _altium_code39_table=self.altium_code39_table,
        )


def child_draw_options(
    view: PcbFabView,
    *,
    project_parameters: tuple[tuple[str, str], ...] | None = None,
    forbidden_special_strings: tuple[str, ...] = (),
) -> PcbFabDrawOptions:
    """The draw options a panel's view draws its child boards with: its own
    draw flags and fonts, plus the child's resolved project parameters and
    per-array forbidden special-string names."""

    return PcbFabDrawOptions(
        project_path=view._project_path,
        project_parameters=project_parameters,
        embedded_board_project_parameters=view._embedded_board_project_parameters,
        forbidden_special_strings=forbidden_special_strings,
        omit_drilled_away_inner_lands=view._omit_drilled_away_inner_lands,
        mask_shapes_without_region=view._mask_shapes_without_region,
        backdrill_start_lands=view._backdrill_start_lands,
        keepout_texts=view._keepout_texts,
        font_policy=view._font_policy,
        installed_fonts=view._installed_fonts,
        # A child's Texts are drawn into the panel's output.
        default_output_strings=view._default_output_strings,
        altium_code39_table=view._barcode_renderer._altium_code39_table,
    )


@dataclass(frozen=True)
class _Stage:
    """One stage handed out: what it was asked for, at which document
    modification, and the stage while a reader holds it."""

    modification: object | None
    options: PcbFabDrawOptions
    compose: bool
    view: weakref.ReferenceType[PcbFabView]

    def matches(
        self,
        options: PcbFabDrawOptions,
        compose: bool,
    ) -> bool:
        return self.compose == compose and self.options == options


# The stages handed out per document. A stage holds its document, so the
# registry holds stages weakly: a document no stage or reader holds goes.
_STAGES: WeakKeyDictionary[AltiumPcbDoc, list[_Stage]] = WeakKeyDictionary()


def draw_stage(
    document: AltiumPcbDoc,
    options: PcbFabDrawOptions,
    *,
    compose_embedded_boards: bool = True,
) -> PcbFabView:
    """The draw stage of ``document`` drawn with ``options``: the one
    already handed out for the document's current revision, else a new one.

    ``compose_embedded_boards`` False draws the board's own content alone,
    its embedded board arrays left out, as a panel draws its copies of a
    child board (one level, AOD-043); on a board with no arrays both are one
    stage."""

    compose = compose_embedded_boards and bool(document.embedded_boards)
    modification = getattr(document, "_modification_token", None)
    stages = _STAGES.setdefault(document, [])
    # Stages no reader holds and stages of an earlier revision go.
    stages[:] = [
        stage
        for stage in stages
        if stage.view() is not None and stage.modification == modification
    ]
    for stage in stages:
        view = stage.view()
        if view is not None and stage.matches(options, compose):
            return view
    view = options.view(document)
    view._composes_embedded_boards = compose
    stages.append(_Stage(modification, options, compose, weakref.ref(view)))
    return view


__all__ = ["PcbFabDrawOptions", "child_draw_options", "draw_stage"]
