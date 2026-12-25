"""One view of a board: its shared draw read with its context, answered by
layer key.

A view's draw stage (``draw_stage``) is shared by every view of the board
that draws alike. What differs per view is its context
(``PcbFabViewContext``): the board inputs (project, variant, BOM rules,
panel options, the output moment), how shapes are expressed (``geometry``),
how a panel's copies are answered (``copies``), how the variant applies
(``variant``) and each layer key's output-time strings. The context is fixed
when the view is built.

``FabView.layers()`` is the layer matrix (``layer_matrix``): one row per
layer key. ``FabView.layer(key)`` answers a key with its items
(``FabLayerItems``), normalized once from the draw on first ask and kept
(``normalize``): a real layer of the board (copper, a plane's film, a solder
mask or paste film, an overlay, a mechanical layer, the keep-out layer), or
a virtual key read from what the view already draws (``virtual_keys``). A
key the board lacks answers empty items.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from os import PathLike
from pathlib import Path
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, cast

from altium_monkey.altium_pcb_enums import PcbLayer
from altium_monkey.altium_pcb_layer_ref import PcbLayerFamily, PcbLayerRef
from msgspec import UNSET

from altium_monkey.fab.geometry.placed import opening_kind
from altium_monkey.fab.view import (
    board_parts,
    body_parts,
    component_parts,
    net_parts,
    padstacks,
    stack_parts,
    virtual_keys,
)
from altium_monkey.fab.view.board_edge_rout import BOARD_EDGE_ROUT_TOOL_NM
from altium_monkey.fab.view.layer_matrix import layer_matrix, read_rows, rows_by_key
from altium_monkey.fab.view.normalize import LayerAnswer, Normalizer, source_ids
from altium_monkey.fab.view.output_strings import PcbFabOutputStrings
from altium_monkey.fab_view_contracts.generated import (
    FabAppearance,
    FabBoard,
    FabBomLine,
    FabBody,
    FabModel,
    FabBoardRegion,
    FabComponent,
    FabCounterhole,
    FabDiagnostic,
    FabDiagnosticRole,
    FabDrillPair,
    FabFontReport,
    FabHole,
    FabLayer,
    FabLayerItems,
    FabNet,
    FabOwner,
    FabPackage,
    FabPadstack,
    FabProfile,
    FabRepeat,
    FabStackup,
    FabViewContext,
)

if TYPE_CHECKING:
    from altium_monkey.altium_pcblib import AltiumPcbFootprint
    from altium_monkey.fab.board_inputs import BoardInputs, BoardOptions
    from altium_monkey.fab_view_contracts.generated import FabBomRules, FabPanelOptions
    from altium_monkey.fab.view.embedded_boards import PcbBoardOccurrence
    from altium_monkey.fab.view.pcb_fab_view import (
        DegenerateStrokes,
        PcbFabDiagnostic,
        PcbFabView,
        PcbProfile,
    )
    from altium_monkey.fab_view_contracts.generated import (
        FabCopies,
        FabDrawOrOmit,
        FabEdgeCutouts,
        FabGeometry,
        FabOutlineArcs,
        FabVariantUse,
        FabVariations,
    )


def _no_strings() -> Mapping[str, PcbFabOutputStrings]:
    return MappingProxyType({})


@dataclass(frozen=True)
class PcbFabViewContext:
    """One view's context, fixed when it is built.

    - ``inputs``: the board inputs (``BoardInputs``) the view states,
      or None for a view drawn without them (no project, Altium's BOM and
      panel settings).
    - ``geometry``: ``plotted`` or ``saved`` shapes.
    - ``copies``: ``flatten`` (a panel's answers add one level of its
      arrays' placed copies, AOD-043) or ``steps`` (its own content only).
    - ``variant``: ``fabrication`` (as for no variant unless the variant
      allows fabrication outputs) or ``applied`` (always).
    - ``variations``: which parts the variant's parameter variations vary:
      ``unique_id`` (the part whose ``SOURCEUNIQUEID`` is the variation
      row's, as Altium's PcbDoc BOM) or ``designator`` (the part of the
      row's designator, as Altium's Pick and Place).
    - ``output_strings``: each layer key's output-time strings; a key it
      does not name draws the board inputs' default strings.
    - ``options``: the view options of a view drawn with no board inputs (a
      library footprint's); a view with inputs draws with theirs.
    - ``bom_rules`` and ``panel``: the BOM rules and panel settings the
      view lists components by, its output's own; None, Altium's.
    """

    inputs: BoardInputs | None = None
    geometry: FabGeometry = "saved"
    copies: FabCopies = "flatten"
    variant: FabVariantUse = "applied"
    variations: FabVariations = "unique_id"
    output_strings: Mapping[str, PcbFabOutputStrings] = field(
        default_factory=_no_strings
    )
    options: BoardOptions | None = None
    bom_rules: FabBomRules | None = None
    panel: FabPanelOptions | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "output_strings", MappingProxyType(dict(self.output_strings))
        )

    def _view_options(self) -> BoardOptions | None:
        """The options the view draws with: the board inputs', else its own."""

        return self.inputs.options if self.inputs is not None else self.options

    @classmethod
    def for_output(
        cls,
        output: OutputName,
        inputs: BoardInputs | None,
        output_strings: Mapping[str, PcbFabOutputStrings],
    ) -> PcbFabViewContext:
        """The context a named output reads the view with: Gerber, SVG and
        the NC drill plotted, IPC-2581 and ODB++ saved, each a
        fabrication output; Pick and Place, BOM and custom items saved with
        the variant applied, Pick and Place varying parameters by designator
        and every other output by UniqueId. Every output flattens a panel's
        copies."""

        return cls(
            inputs=inputs,
            geometry="plotted" if output in _PLOTTED_OUTPUTS else "saved",
            copies="flatten",
            variant="fabrication" if output in _FABRICATION_OUTPUTS else "applied",
            variations="designator" if output == "pnp" else "unique_id",
            output_strings=output_strings,
        )

    @property
    def degenerate_strokes(self) -> DegenerateStrokes:
        """What becomes of a stroke whose centreline is one point when
        plotted: the view options' choice (``BoardOptions``), else
        ``draw``."""

        options = self._view_options()
        return options.degenerate_strokes if options is not None else "draw"

    @property
    def unconnected_inner_lands(self) -> FabDrawOrOmit:
        """Inner-layer lands with no connection: the view options' choice
        (``BoardOptions``), else ``draw``, as Altium's Gerber draws them
        without ``IncludeUnconnectedMidLayerPads``."""

        options = self._view_options()
        return options.unconnected_inner_lands if options is not None else "draw"

    @property
    def outline_arcs(self) -> FabOutlineArcs:
        """How a slot's cavity outline is stated: the view options' choice
        (``BoardOptions``), else ``exact``."""

        options = self._view_options()
        return options.outline_arcs if options is not None else "exact"

    @property
    def merge_net_ties(self) -> bool:
        """Whether the nets each net tie joins are merged: the view
        options' choice (``BoardOptions``), else not."""

        options = self._view_options()
        return options.merge_net_ties if options is not None else False

    @property
    def edge_cutouts(self) -> FabEdgeCutouts:
        """How ``profile()`` states a cutout touching the outline or lying
        outside the board: the view options' choice (``BoardOptions``),
        else ``saved``."""

        options = self._view_options()
        return options.edge_cutouts if options is not None else "saved"

    @property
    def hidden_component_texts(self) -> FabDrawOrOmit:
        """A component's designator or comment hidden by its NAMEON or
        COMMENTON: the view options' choice (``BoardOptions``), else
        ``omit``, as Altium's outputs leave it out."""

        options = self._view_options()
        return options.hidden_component_texts if options is not None else "omit"

    @property
    def board_edge_rout_tool(self) -> int:
        """The board-edge rout tool's diameter in nm (``ROUT``): the view
        options' ``board_edge_rout_tool_nm``, else Altium's OutJob default."""

        options = self._view_options()
        return (
            options.board_edge_rout_tool_nm
            if options is not None
            else BOARD_EDGE_ROUT_TOOL_NM
        )


# The board scopes the components and what is read from them file
# their notes under.
_COMPONENT_SCOPES = frozenset({"components", "packages", "bodies", "bom"})
# The outputs a view's context is named for (``PcbFabViewContext.for_output``).
type OutputName = Literal[
    "gerber", "nc_drill", "svg", "ipc2581", "odbpp", "pnp", "bom", "custom"
]
_PLOTTED_OUTPUTS = frozenset({"gerber", "svg", "nc_drill"})
_FABRICATION_OUTPUTS = frozenset({"gerber", "svg", "nc_drill", "ipc2581", "odbpp"})
# The real layers the answers draw, by the role their output layer has.
_REAL_ROLES = frozenset({"conductor", "solder_mask", "paste", "silkscreen"})
# The surfaces Altium writes a Gerber of for every board, listed or not.
_STANDARD_SURFACES: tuple[tuple[PcbLayer, str], ...] = (
    (PcbLayer.TOP, "conductor"),
    (PcbLayer.BOTTOM, "conductor"),
    (PcbLayer.TOP_OVERLAY, "silkscreen"),
    (PcbLayer.BOTTOM_OVERLAY, "silkscreen"),
    (PcbLayer.TOP_PASTE, "paste"),
    (PcbLayer.BOTTOM_PASTE, "paste"),
    (PcbLayer.TOP_SOLDER, "solder_mask"),
    (PcbLayer.BOTTOM_SOLDER, "solder_mask"),
)


@dataclass(frozen=True, slots=True)
class _RealLayer:
    """A real layer key: its role, its layer, the film a mask or paste key
    is (0 the main film, ``n`` a numbered film), and the token of the layer
    whose strings a numbered film draws when it has none of its own."""

    role: str
    ref: PcbLayerRef
    film: int
    base: str


class FabView:
    """One view of a board: its draw stage (a ``PcbFabView``) read with its
    context (``PcbFabViewContext``). ``Fab.view()`` gives one, and
    ``FabView.from_json`` reads one back from its dump (``to_json``).

    Each layer key's answer is drawn, normalized and kept on its first ask;
    answers are shared without copies and are read-only. Every query checks
    the draw's bound revision first (``_assert_current_revision``), so a
    board marked modified and changed refuses its answers.
    """

    def __init__(
        self,
        draw: PcbFabView,
        context: PcbFabViewContext,
        step: str = "s0",
        steps: dict[Path, str] | None = None,
    ) -> None:
        self._draw = draw
        self._context = context
        self._step = step
        # The step of each child board of the panel's tree (``step_ids``),
        # shared by the panel's view and every child view below it.
        self._steps = steps
        self._answers: dict[str, LayerAnswer] = {}
        self._films: dict[str, LayerAnswer] = {}
        self._real: dict[str, _RealLayer] | None = None
        self._matrix: tuple[FabLayer, ...] | None = None
        self._read: tuple[FabLayer, ...] | None = None
        self._rows: dict[str, FabLayer] | None = None
        self._parts: dict[str, object] = {}
        self._repour_result: object | None = None

    def context(self) -> FabViewContext:
        """The context the view is read with, as its dump states it
        (``dump.stated_context``)."""

        from altium_monkey.fab.view.dump import stated_context

        return self._part("context", stated_context)

    def drill_pairs(self) -> tuple[FabDrillPair, ...]:
        """The board's drill pairs, numbered as Altium numbers its drill
        files."""

        return self._part("drill_pairs", board_parts.drill_pairs)

    def layers(self) -> tuple[FabLayer, ...]:
        """The layer matrix: every layer key the view answers, one row each,
        in Altium's IPC-2581 layer order (``layer_matrix``)."""

        self._draw._assert_current_revision()
        if self._matrix is None:
            self._matrix = layer_matrix(self._draw, self._read_rows())
        return self._matrix

    def layer(self, key: str) -> FabLayerItems:
        """The items of layer ``key``; empty items for a key the board
        lacks. On-demand virtual layer keys (``CUTOUTS``, ``PIN1_TOP``,
        ``DIODES_TOP``, ``ASSEMBLY_OUTLINES_TOP``, etc.) are computed with
        default ``VirtualLayerOptions`` when not in the board's layer matrix."""

        from altium_monkey.fab.virtual import is_virtual_layer_key

        if is_virtual_layer_key(key) and key not in rows_by_key(self.layers()):
            return self.virtual_layer(key).to_fab_layer_items()
        return self._answer(key).items

    def virtual_layer(self, key: str, options: object | None = None) -> object:
        """Compute an on-demand board-derived virtual layer (``CUTOUTS``,
        ``PIN1_TOP``/``BOTTOM``, ``DIODES_TOP``/``BOTTOM``,
        ``ASSEMBLY_OUTLINES_TOP``/``BOTTOM``, ``ASSEMBLY_DESIGNATORS_TOP``/``BOTTOM``)
        as a ``VirtualLayerResult`` usable by Gerber, SVG, and IPC-2581."""

        from altium_monkey.fab.virtual import (
            VirtualLayerOptions,
            build_virtual_layer,
        )

        self._draw._assert_current_revision()
        resolved = (
            options
            if isinstance(options, VirtualLayerOptions)
            else VirtualLayerOptions()
            if options is None
            else None
        )
        if resolved is None:
            raise TypeError(
                f"virtual_layer options must be VirtualLayerOptions or None, got {type(options).__name__}"
            )
        return build_virtual_layer(self, key, resolved)

    def holes(self) -> tuple[FabHole, ...]:
        """Every drilled hole (``board_parts.holes_part``)."""

        return self._holes_part().items

    def counterholes(self) -> tuple[FabCounterhole, ...]:
        """Every counterbore and countersink."""

        return self._counterholes_part().items

    def profile(self) -> FabProfile | None:
        """The board's outline and cutouts as saved; None without one."""

        return self._profile_part().profile

    def repeats(self) -> tuple[FabRepeat, ...]:
        """Each copy of a child board, as a repeat of the child's step."""

        return self._repeats_part().repeats

    def board(self) -> FabBoard:
        """This view's step: ``s0``, its file and its user origin."""

        return self._board_part().board

    def child(self, step: str) -> FabView | None:
        """A child board's own view (``step`` from ``repeats()``), read with
        this view's context; None for a step the repeats name no child for, or
        one the draw does not hold. Under ``steps`` the child's view states
        its own content alone, as the panel's does: a nested panel's own
        copies are its own repeats."""

        for child in self._repeats_part().children:
            if child.step == step and child.view is not None:
                return fab_view(
                    self._child_draw(child.view),
                    self._context,
                    step,
                    self._tree_steps(),
                )
        return None

    def _child_draw(self, composed: PcbFabView) -> PcbFabView:
        """A child board's draw for its view: its copies composed one level
        (``flatten``), else its own content alone (``steps``)."""

        if self._context.copies == "flatten":
            return composed
        from altium_monkey.fab.view.draw_stage import child_draw_options, draw_stage

        return draw_stage(
            composed._pcbdoc,
            child_draw_options(
                self._composed(),
                project_parameters=composed._project_parameters_raw,
            ),
            compose_embedded_boards=False,
        )

    def _tree_steps(self) -> dict[Path, str]:
        """The step of each child board of the panel's tree: the panel's
        view numbers them (``step_ids``), its child views share them."""

        if self._steps is None:
            self._steps = board_parts.step_ids(self._composed())
        return self._steps

    def _step_id(self, path: Path) -> str:
        """A child board's step in the panel's tree."""

        return self._tree_steps()[path]

    def stackup(self) -> FabStackup | None:
        """The board's stackup (``stack_parts.stackup_part``)."""

        return self._stackup_part().stackup

    def regions(self) -> tuple[FabBoardRegion, ...]:
        """The board regions with their substacks and bends."""

        return self._regions_part().regions

    def appearance(self) -> FabAppearance | None:
        """The board's authored display colours; None where none is saved."""

        return self._part("appearance", stack_parts.appearance_part)

    def fonts(self) -> FabFontReport:
        """The fonts the board's Texts use, judged by the installed-font
        list; no entries where no Text uses one."""

        return self._fonts_part().report

    def diagnostics(self, scope: str) -> tuple[FabDiagnostic, ...]:
        """A scope's diagnostics: a layer key's (its answer's own: each item
        it leaves out, in draw order, then the draw's diagnostics, then a
        drill film's of its layer's artwork), or a board part's: ``holes``
        (the holes', then each hole it leaves out, then the counterholes',
        then each counterhole it leaves out), ``profile``, ``board``
        (the board's step and copies, its stackup, regions and the saved
        values read as Altium's defaults), ``fonts`` (the fonts its Texts
        use, which draws every layer that draws Text), ``components`` (the
        variant, each board's components and the copy designators),
        ``packages``, ``bodies`` or ``bom``, each its own role."""

        rows = rows_by_key(self.layers())
        if scope in rows:
            answer = self._answer(scope)
            items = (
                *answer.notes(),
                *answer.diagnostics,
                *answer.artwork_diagnostics,
            )
            return self._diagnostics(
                cast(FabDiagnosticRole, rows[scope].role), scope, items
            )
        if scope == "holes":
            holes, counterholes = self._holes_part(), self._counterholes_part()
            items = (
                *holes.diagnostics,
                *holes.notes(),
                *counterholes.diagnostics,
                *counterholes.notes(),
            )
        elif scope == "profile":
            items = self._profile_part().diagnostics
        elif scope == "board":
            items = (
                *self._board_part().diagnostics,
                *self._repeats_part().diagnostics,
                *self._stackup_part().diagnostics,
                *self._regions_part().diagnostics,
                *self._part("source_values", board_parts.source_value_notes),
            )
        elif scope == "fonts":
            items = self._fonts_part().diagnostics
        elif scope in _COMPONENT_SCOPES:
            return self._component_diagnostics(scope)
        else:
            return ()
        return self._diagnostics(cast(FabDiagnosticRole, scope), None, items)

    def _component_diagnostics(self, scope: str) -> tuple[FabDiagnostic, ...]:
        """The notes of the components and what is read from them."""

        if scope == "components":
            notes = self._part("component_notes", component_parts.component_notes)
        elif scope == "packages":
            notes = self._packages_part().notes
        elif scope == "bom":
            notes = self._part("bom_table", component_parts.bom_part).notes
        else:
            return tuple(
                FabDiagnostic(
                    role="bodies",
                    severity=note.severity,
                    code=note.code,
                    source=f"body.{note.index}",
                    step=self._step,
                    message=note.message,
                )
                for note in self._bodies_part().notes
            )
        return self._diagnostics(cast(FabDiagnosticRole, scope), None, notes)

    def _diagnostics(
        self,
        role: FabDiagnosticRole,
        key: str | None,
        items: Sequence[PcbFabDiagnostic],
    ) -> tuple[FabDiagnostic, ...]:
        ids = source_ids(self._draw)
        return tuple(
            FabDiagnostic(
                role=role,
                layer_key=key if key is not None else UNSET,
                severity=item.severity,
                code=item.code,
                source=ids.source(item.source_object, item.board_copy),
                step=self._step,
                copy=item.board_copy if item.board_copy is not None else UNSET,
                message=item.message,
            )
            for item in items
        )

    def nets(self) -> tuple[FabNet, ...]:
        """Every net of the board's records, then each copy's, with its
        classes and net-tie group (``net_parts``)."""

        return self._nets_part().nets

    def owners(self) -> tuple[FabOwner, ...]:
        """Every pad and via as an owner (``padstacks.owners_part``)."""

        return self._part("owners", padstacks.owners_part)

    def padstacks(self) -> tuple[FabPadstack, ...]:
        """Every owner's padstack, over every copper, mask and paste key."""

        return self._padstacks_part().padstacks

    def bodies(self) -> tuple[FabBody, ...]:
        """Every 3D body the board and its copies place (``body_parts``)."""

        return self._bodies_part().bodies

    def models(self) -> tuple[FabModel, ...]:
        """The embedded STEP models the board's own bodies draw."""

        return self._bodies_part().models

    def model_bytes(self, model: str) -> bytes:
        """One embedded model's decompressed STEP bytes (``model.<index>``)."""

        return body_parts.model_bytes(self, model)

    def components(self) -> tuple[FabComponent, ...]:
        """Every component the view places (``component_parts``)."""

        return self._part("components", component_parts.view_components)

    def placements(self) -> tuple[FabComponent, ...]:
        """Every component as ``components()`` answers it, but with no
        package, placed from its records alone
        (``component_parts.placed_components``): its identity (designator,
        UniqueId), side, placement and centre, pins and parameters, without
        the package table, its owners and padstacks, or the copper, holes
        and mask openings its pins join. What Pick and Place, a BOM whose
        rules name no package, X2 ``.C`` and pcb-svg's attributes read; a
        dumped view answers it from its components, less their packages."""

        return self._part("placed_components", component_parts.placed_components)

    def packages(self) -> tuple[FabPackage, ...]:
        """One package per footprint (``package_parts.package_table``)."""

        return self._packages_part().packages

    def bom(self) -> tuple[FabBomLine, ...]:
        """The BOM lines of the view's components."""

        return self._part("bom_table", component_parts.bom_part).lines

    def attach_compiled_design(self, compiled: object) -> None:
        """Attach an already-compiled schematic design to avoid re-compiling .SchDoc files."""
        from altium_monkey.altium_compiled_design_model import AltiumCompiledDesign
        from altium_monkey.fab.view.schematic_params import SchematicParameterIndex

        if not isinstance(compiled, AltiumCompiledDesign):
            raise TypeError(
                f"compiled must be an AltiumCompiledDesign, got {type(compiled).__name__}"
            )
        self._draw._schematic_params = SchematicParameterIndex.from_compiled_design(
            compiled
        )
        self._parts.pop("schematic_matches", None)

    def _get_or_build_schematic_params(self) -> object:
        from altium_monkey.fab.view.schematic_params import SchematicParameterIndex

        cached = self._draw._schematic_params
        if cached is not None:
            return cached
        project = (
            self._context.inputs.project if self._context.inputs is not None else None
        )
        if project is not None:
            index = SchematicParameterIndex.from_project_path(project)
            self._draw._schematic_compile_count += 1
        else:
            index = SchematicParameterIndex.empty()
        self._draw._schematic_params = index
        return index

    def _get_or_build_child_schematic_params(self, child_pcbdoc: Path) -> object:
        from altium_monkey.fab.board_inputs import find_board_project
        from altium_monkey.fab.view.schematic_params import SchematicParameterIndex

        canonical = child_pcbdoc.resolve()
        cached = self._draw._child_schematic_params.get(canonical)
        if cached is not None:
            return cached
        lookup = find_board_project(canonical)
        if lookup.project is not None:
            index = SchematicParameterIndex.from_project_path(lookup.project)
            self._draw._schematic_compile_count += 1
        else:
            index = SchematicParameterIndex.empty()
        self._draw._child_schematic_params[canonical] = index
        return index

    def _schematic_compile_count(self) -> int:
        """Number of project schematic compilations performed on this draw stage."""
        return int(self._draw._schematic_compile_count)

    def _schematic_matches(self) -> object:
        from altium_monkey.fab.view.schematic_params import (
            PcbComponentIdentity,
            SchematicComponentMatch,
            SchematicMatches,
            SchematicParameterIndex,
        )

        def build(_view: FabView) -> object:
            own_index = cast(
                SchematicParameterIndex, self._get_or_build_schematic_params()
            )
            own_identities: list[PcbComponentIdentity] = []
            copy_groups: dict[tuple[str, Path], list[PcbComponentIdentity]] = {}
            for record in self._placements_part().records:
                raw = getattr(record.item.source_object, "raw_record", None) or {}
                uid = str(raw.get("SOURCEUNIQUEID", "") or "")
                designator = record.item.designator.strip()
                if record.copy is None:
                    own_identities.append(
                        PcbComponentIdentity(
                            component_id=f"component.{record.item.ordinal}",
                            source_unique_id=uid,
                            designator=designator,
                            copy=None,
                        )
                    )
                elif record.child is not None:
                    key = (record.copy, record.child.child_path.resolve())
                    copy_groups.setdefault(key, []).append(
                        PcbComponentIdentity(
                            component_id=f"{record.copy}/component.{record.item.ordinal}",
                            source_unique_id=uid,
                            designator=designator,
                            copy=record.copy,
                        )
                    )

            own_matches = own_index.resolve_components(own_identities, step=self._step)
            load_diags = list(own_matches.load_diagnostics)
            by_id: dict[str, SchematicComponentMatch] = dict(
                own_matches.by_component_id
            )
            seen_child_paths: set[Path] = set()
            for (_copy_id, child_path), identities in copy_groups.items():
                child_index = cast(
                    SchematicParameterIndex,
                    self._get_or_build_child_schematic_params(child_path),
                )
                child_matches = child_index.resolve_components(
                    identities, step=self._step
                )
                if child_path not in seen_child_paths:
                    seen_child_paths.add(child_path)
                    load_diags.extend(child_matches.load_diagnostics)
                by_id.update(child_matches.by_component_id)
            return SchematicMatches(
                step=self._step,
                load_diagnostics=tuple(load_diags),
                by_component_id=by_id,
            )

        return self._part("schematic_matches", build)

    def _schematic_param_lookup(self, component_id: str) -> object | None:
        from altium_monkey.fab.view.schematic_params import (
            SchematicMatches,
            SchematicParamLookup,
        )

        matches = cast(SchematicMatches, self._schematic_matches())
        entry = matches.by_component_id.get(component_id)
        return SchematicParamLookup(
            load_diagnostics=matches.load_diagnostics,
            matched=entry.matched if entry is not None else None,
            match_diagnostic=entry.diagnostic if entry is not None else None,
            step=matches.step,
        )

    def _component_variant_param_overrides(
        self, component_id: str
    ) -> Mapping[str, str] | None:
        return component_parts.variant_parameter_overrides_for(self, component_id)

    def _component_variant_param_override(
        self, component_id: str, param_name: str
    ) -> str | None:
        from altium_monkey.altium_text_semantics import altium_name_key

        overrides = self._component_variant_param_overrides(component_id)
        if not overrides:
            return None
        wanted = param_name.strip()
        if not wanted:
            return None
        wanted_key = altium_name_key(wanted)
        for name, value in overrides.items():
            if altium_name_key(name.strip()) == wanted_key:
                return value
        return None

    @classmethod
    def from_json(cls, data: bytes | str) -> FabView:
        """The view a JSON dump holds (``to_json``), decoded through the
        generated codec: its board's step, answering every query from the
        dump (``dumped.DumpedFabView``).

        Raises ``GeneratedSchemaDecodeError`` when the payload does not pass
        the generated schema."""

        from altium_monkey.fab.view.dump import decode_fab_view
        from altium_monkey.fab.view.dumped import DumpedFabView

        dump = decode_fab_view(data)
        return DumpedFabView(dump, dump.steps[0])

    @classmethod
    def from_file(cls, path: str | PathLike[str]) -> FabView:
        """The view a dump file holds (``to_json``, ``dump.write_fab_view``),
        read from ``path`` and decoded through the generated codec.

        Raises ``GeneratedSchemaDecodeError`` when the file does not pass
        the generated schema, and ``OSError`` when it cannot be read."""

        from altium_monkey.fab.view.dump import read_fab_view
        from altium_monkey.fab.view.dumped import DumpedFabView

        dump = read_fab_view(path)
        return DumpedFabView(dump, dump.steps[0])

    def to_json(self, layers: Sequence[str] | None = None) -> bytes:
        """The view's dump (``altium_monkey.fab_view.a0``), validated by the
        generated codec: every query's answer, or with ``layers`` only those
        keys' (``dump.fab_view_dump``)."""

        from altium_monkey.fab.view.dump import FAB_VIEW_SCHEMA, fab_view_dump

        from altium_monkey.fab_view_contracts.generated.codecs import (
            GeneratedStructuralCodec,
        )

        return GeneratedStructuralCodec().encode(
            FAB_VIEW_SCHEMA, fab_view_dump(self, layers)
        )

    def _packages_part(self) -> component_parts.PackagesPart:
        return self._part("packages", component_parts.packages_part)

    def _components_part(self) -> component_parts.ComponentsPart:
        return self._part("component_records", component_parts.components_part)

    def _placements_part(self) -> component_parts.ComponentsPart:
        return self._part("component_placements", component_parts.placements_part)

    def _placed_component_diagnostics(self) -> tuple[FabDiagnostic, ...]:
        """``diagnostics("components")`` of the components placed from
        their records alone (``placements``): what Pick and Place reports
        without drawing their pins."""

        notes = self._part("placed_notes", component_parts.placed_notes)
        return self._diagnostics("components", None, notes)

    def _bodies_part(self) -> body_parts.BodiesPart:
        return self._part("bodies", body_parts.bodies_part)

    def _owner_records(self) -> tuple[padstacks.OwnerRecord, ...]:
        return self._part("owner_records", padstacks.owner_records)

    def _padstacks_part(self) -> padstacks.PadstacksPart:
        return self._part("padstacks", padstacks.padstacks_part)

    def _nets_part(self) -> net_parts.NetsPart:
        return self._part("nets", net_parts.nets_part)

    def _fonts_part(self) -> board_parts.FontsPart:
        return self._part("fonts", board_parts.fonts_part)

    def _stackup_part(self) -> stack_parts.StackupPart:
        return self._part("stackup", stack_parts.stackup_part)

    def _regions_part(self) -> stack_parts.RegionsPart:
        return self._part("regions", stack_parts.regions_part)

    def _copies(self) -> tuple[tuple[PcbBoardOccurrence, PcbProfile], ...]:
        """The copies whose content the view's answers carry: every copy of
        a panel's arrays under ``flatten``; none under ``steps``, where a
        child's content is its own view's (``child()``)."""

        from altium_monkey.fab.view.embedded_boards import board_copy_profiles

        if self._context.copies != "flatten":
            return ()
        return board_copy_profiles(self._draw)

    def _composed(self) -> PcbFabView:
        """The draw that composes the board's copies: the view's own under
        ``flatten``; under ``steps``, the board's composing draw stage, which
        the repeats and the children read."""

        if self._context.copies == "flatten":
            return self._draw
        from altium_monkey.fab.view.draw_stage import PcbFabDrawOptions, draw_stage

        inputs = self._context.inputs
        options = inputs._draw_options() if inputs is not None else PcbFabDrawOptions()
        return draw_stage(self._draw._pcbdoc, options)

    def _part[T](self, name: str, build: Callable[[FabView], T]) -> T:
        """A board part, built on first ask and kept."""

        self._draw._assert_current_revision()
        if name not in self._parts:
            self._parts[name] = build(self)
        return cast(T, self._parts[name])

    def _holes_part(self) -> board_parts.HolesPart:
        return self._part("holes", board_parts.holes_part)

    def _counterholes_part(self) -> board_parts.CounterholesPart:
        return self._part("counterholes", board_parts.counterholes_part)

    def _profile_part(self) -> board_parts.ProfilePart:
        return self._part("profile", board_parts.profile_part)

    def _repeats_part(self) -> board_parts.RepeatsPart:
        return self._part("repeats", board_parts.repeats_part)

    def _board_part(self) -> board_parts.BoardPart:
        footprint = self._draw._footprint
        if footprint is not None:
            return self._part(
                "board",
                lambda view: board_parts.footprint_board_part(
                    footprint.name, view._step
                ),
            )
        return self._part(
            "board",
            lambda view: board_parts.board_part(view._draw._pcbdoc, view._step),
        )

    def _read_rows(self) -> tuple[FabLayer, ...]:
        """The drawn keys' rows in the order the view reads their items
        (``read_rows``)."""

        self._draw._assert_current_revision()
        if self._read is None:
            self._read = read_rows(self._draw)
        return self._read

    def _answer(self, key: str) -> LayerAnswer:
        """A layer key's answer, with its draw items beside its items."""

        self._draw._assert_current_revision()
        found = self._answers.get(key)
        if found is None:
            found = self._answers[key] = self._drawn_answer(key, all_films=False)
        return found

    def _films_answer(self, key: str) -> LayerAnswer:
        """A mask or paste layer's answer with every film's openings, the
        Texts no film draws included, which IPC-2581 writes on the one
        layer (AOD-017)."""

        self._draw._assert_current_revision()
        found = self._films.get(key)
        if found is None:
            found = self._films[key] = self._drawn_answer(key, all_films=True)
        return found

    def _normalizer(self, key: str) -> Normalizer:
        """A normalizer of a layer key's items in the view's geometry."""

        return Normalizer(
            key,
            source_ids(self._draw),
            plotted=self._context.geometry == "plotted",
            degenerate=self._context.degenerate_strokes,
        )

    def _drawn_answer(self, key: str, *, all_films: bool) -> LayerAnswer:
        layer = self._real_layers().get(key)
        if layer is None:
            answer = self._virtual_answer(key)
            return answer
        strings = self._context.output_strings
        own = strings.get(key, strings.get(layer.base))
        items, diagnostics = _drawn(
            self._draw,
            layer,
            own,
            None if all_films else layer.film,
            hidden_texts=self._context.hidden_component_texts == "omit",
        )
        if not layer.film and layer.ref.family != PcbLayerFamily.INTERNAL_PLANE:
            # The Regions left out after a custom-pad body draw on no
            # film; each is noted on the layer it would draw on.
            diagnostics = (
                *diagnostics,
                *self._draw._left_out_region_notes_on(layer.ref),
            )
        normalizer = self._normalizer(key)
        for item in items:
            normalizer.add(item, _kind(layer.role, item))
        answer = normalizer.finish(diagnostics)
        if (
            self._context.inputs is not None
            and self._context.inputs.options.repour_polygons
            and layer.role == "conductor"
            and layer.ref.family != PcbLayerFamily.INTERNAL_PLANE
        ):
            answer = self._apply_repour(key, answer)
        return answer

    def _apply_repour(self, key: str, answer: LayerAnswer) -> LayerAnswer:
        from altium_monkey.pour import PourResult, repour_board
        from altium_monkey.pour._fab_bridge import apply_repour_to_layer_answer

        if self._repour_result is None:
            self._repour_result = repour_board(self._draw._pcbdoc)
        assert isinstance(self._repour_result, PourResult)
        return apply_repour_to_layer_answer(
            self._draw._pcbdoc, key, self._repour_result, answer
        )

    def _virtual_answer(self, key: str) -> LayerAnswer:
        """A virtual key's answer, by its row's role (``virtual_keys``)."""

        if self._rows is None:
            self._rows = rows_by_key(self.layers())
        row = self._rows.get(key)
        answer = _VIRTUAL.get(row.role) if row is not None else None
        if row is None or answer is None:
            return LayerAnswer(FabLayerItems(key=key), (), 0, ())
        return answer(self, row)

    def _real_layers(self) -> dict[str, _RealLayer]:
        """The board's real layer keys: its stack's layers (a mask or paste
        layer's numbered films after it), the standard surfaces, its
        mechanical layers and the keep-out layer."""

        if self._real is not None:
            return self._real
        draw = self._draw
        found: dict[str, _RealLayer] = {}
        for occurrence in draw._output_layers():
            ref = occurrence.layer.ref
            role = occurrence.material_role
            if role not in _REAL_ROLES or ref.token in found:
                continue
            found[ref.token] = _RealLayer(role, ref, 0, ref.token)
            for film in draw._surface_films(ref)[1:]:
                found[f"{ref.token}{film.number}"] = _RealLayer(
                    role, ref, film.number, ref.token
                )
        for legacy, role in _STANDARD_SURFACES:
            ref = PcbLayerRef.from_legacy(legacy)
            found.setdefault(ref.token, _RealLayer(role, ref, 0, ref.token))
        for ref in draw._mechanical_layers():
            found.setdefault(ref.token, _RealLayer("mechanical", ref, 0, ref.token))
        keepout = PcbLayerRef.from_legacy(PcbLayer.KEEPOUT)
        found[keepout.token] = _RealLayer("keepout", keepout, 0, keepout.token)
        self._real = found
        return found


# Each virtual key's answer, by its row's role; a dielectric has none.
_VIRTUAL = {
    "pad_master": virtual_keys.pad_master,
    "drill_guide": virtual_keys.drill_film,
    "drill_drawing": virtual_keys.drill_film,
    "profile": virtual_keys.profile_film,
    "rout": virtual_keys.board_edge_rout,
    "plane_copper": virtual_keys.plane_copper,
    "mask_cover": virtual_keys.mask_cover,
}


def _drawn(
    draw: PcbFabView,
    layer: _RealLayer,
    strings: PcbFabOutputStrings | None,
    film: int | None,
    *,
    hidden_texts: bool = True,
) -> tuple[Sequence[object], Sequence[PcbFabDiagnostic]]:
    """A real layer's drawn items and diagnostics: copper or a plane's
    film, a mask or paste film (``film`` None, every film), an overlay, or a
    mechanical or keep-out layer's artwork; a component's text hidden by
    NAMEON or COMMENTON left out unless ``hidden_texts`` is False."""

    ref = layer.ref
    if layer.role == "conductor":
        if ref.family == PcbLayerFamily.INTERNAL_PLANE:
            return draw._plane_film(ref, output_strings=strings)
        return draw._copper_layer(ref, output_strings=strings)
    if layer.role == "solder_mask":
        return draw._solder_mask_openings(ref, film=film, output_strings=strings)
    if layer.role == "paste":
        return draw._paste_openings(ref, film=film, output_strings=strings)
    if layer.role == "silkscreen":
        return draw._legend_layer(
            ref,
            output_strings=strings,
            respect_component_text_visibility=hidden_texts,
        )
    return draw._artwork_layer(
        ref,
        output_strings=strings,
        respect_component_text_visibility=hidden_texts,
    )


def _kind(role: str, item: object) -> str:
    """A draw item's kind: a mask or paste opening's by its source
    (``opening_kind``), any other the view's."""

    if role in ("solder_mask", "paste"):
        return opening_kind(role, getattr(item, "source_object", None))
    return str(getattr(item, "kind"))


def fab_view(
    draw: PcbFabView,
    context: PcbFabViewContext,
    step: str = "s0",
    steps: dict[Path, str] | None = None,
) -> FabView:
    """The view of ``draw`` read with ``context`` as step ``step`` (``s0``,
    or a child's own step, with the panel's tree's ``steps``): the one
    already built on the draw stage for an equal context and step, else a
    new one, kept there."""

    for view in draw._fab_views:
        if view._context == context and view._step == step:
            return view
    view = FabView(draw, context, step, steps)
    draw._fab_views.append(view)
    return view


def footprint_view(
    footprint: AltiumPcbFootprint,
    *,
    parameters: Mapping[str, str] | None = None,
    hidden_component_texts: FabDrawOrOmit = "omit",
    degenerate_strokes: FabDrawOrOmit = "draw",
) -> FabView:
    """A library footprint's view as its SVG images read it: plotted, at the
    footprint's own origin, its special strings drawn with ``parameters``.
    A footprint has no board rules, so a Rule-mode solder mask or paste
    expansion draws as zero, as Altium's PcbLib editor previews it; its
    ``board()`` is named by the footprint, and it states no profile,
    placements or nets."""

    from altium_monkey.fab.board_inputs import BoardOptions
    from altium_monkey.fab.view.pcb_fab_view import PcbFabView

    draw = PcbFabView._for_footprint_svg(footprint, project_parameters=parameters)
    context = PcbFabViewContext(
        geometry="plotted",
        copies="flatten",
        variant="fabrication",
        options=BoardOptions(
            hidden_component_texts=hidden_component_texts,
            degenerate_strokes=degenerate_strokes,
        ),
    )
    return fab_view(draw, context)


__all__ = ["FabView", "PcbFabViewContext", "fab_view", "footprint_view"]
