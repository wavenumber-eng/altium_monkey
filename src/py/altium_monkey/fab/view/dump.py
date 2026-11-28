"""A Fab view's dump (``altium_monkey.fab_view.a0``): its context and each
step's answers, a plain serialization of the queries in their order, through
the generated codec.

``fab_view_dump`` asks every query of a view (``FabView``) and states the
answers as ``FabViewA0``:

- ``context``: ``FabView.context()``.
- ``steps``: the view's own step (``s0``), then each child board its copies
  place, once, in the order the repeats first name them (``s1`` and on),
  each child read with the same context as its own view (``child()``). A
  child's own copies are not followed.
- each step: ``board()``; ``layers()`` (or only the chosen keys' rows, in
  matrix order); ``layer(key)`` for each row, in its order; then
  ``drill_pairs()``, ``holes()``, ``counterholes()``, ``profile()``,
  ``repeats()``, ``owners()``, ``padstacks()``, ``components()``,
  ``packages()``, ``bodies()``, ``models()``, ``nets()``, ``stackup()``,
  ``regions()``, ``appearance()``, ``bom()`` and ``fonts()``; and the
  diagnostics: each row's key's, in matrix order, then each board scope's
  in ``PART_SCOPES`` order. Item order is the answers' order and is
  normative.

A board with no stack rows states an empty stackup: no rows, no substacks
and no thickness. ``write_fab_view`` writes a dump and ``read_fab_view``
reads one; a dump is validated against the generated schema when written
and when read.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import chain
from os import PathLike
from pathlib import Path
from typing import TYPE_CHECKING

from msgspec import UNSET

import altium_monkey
from altium_monkey.fab_view_contracts.generated import (
    FabDiagnostic,
    FabOutputString,
    FabOutputStrings,
    FabParameter,
    FabProducer,
    FabProject,
    FabStackup,
    FabStepData,
    FabViewA0,
    FabViewContext,
    FabViewOptions,
)
from altium_monkey.fab_view_contracts.generated.codecs import (
    GeneratedStructuralCodec,
)

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc
    from altium_monkey.fab.view.output_strings import PcbFabOutputStrings
    from altium_monkey.fab.view.queries import FabView

# The contract's schema id.
FAB_VIEW_SCHEMA = "altium_monkey.fab_view.a0"
# The board scopes whose diagnostics follow the layers', in this order
# (``FabView.diagnostics``).
PART_SCOPES = (
    "holes",
    "profile",
    "board",
    "fonts",
    "components",
    "packages",
    "bodies",
    "bom",
)
# The output-time special strings a Text can name: each one's name, its
# attribute on ``PcbFabOutputStrings``, and whether its value is per layer.
OUTPUT_STRINGS = (
    (".Plot_File_Name", "plot_file_name", True),
    (".Printout_Name", "printout_name", True),
    (".Print_Date", "print_date", False),
    (".Print_Time", "print_time", False),
    (".Print_Scale", "print_scale", False),
)
_NO_STACKUP = FabStackup(thickness=0, rows=(), substacks=())


def fab_view_dump(view: FabView, layers: Sequence[str] | None = None) -> FabViewA0:
    """The view's dump: its context, its own step and every child step of
    its tree, each once, breadth first."""

    steps = [step_data(view, layers)]
    stated = {view.board().step}
    level = [view]
    while level:
        below: list[FabView] = []
        for parent in level:
            for child in parent._repeats_part().children:
                found = parent.child(child.step)
                if found is None or child.step in stated:
                    continue
                stated.add(child.step)
                steps.append(step_data(found, layers))
                below.append(found)
        level = below
    return FabViewA0(schema=FAB_VIEW_SCHEMA, context=view.context(), steps=tuple(steps))


def step_data(view: FabView, layers: Sequence[str] | None = None) -> FabStepData:
    """One view's answers, every layer's or the chosen keys'."""

    rows = view.layers()
    if layers is not None:
        chosen = set(layers)
        rows = tuple(row for row in rows if row.key in chosen)
    profile, appearance = view.profile(), view.appearance()
    return FabStepData(
        board=view.board(),
        layers=rows,
        items=tuple(view.layer(row.key) for row in rows),
        drill_pairs=view.drill_pairs(),
        holes=view.holes(),
        counterholes=view.counterholes(),
        profile=profile if profile is not None else UNSET,
        repeats=view.repeats(),
        owners=view.owners(),
        padstacks=view.padstacks(),
        components=view.components(),
        packages=view.packages(),
        bodies=view.bodies(),
        models=view.models(),
        nets=view.nets(),
        stackup=view.stackup() or _NO_STACKUP,
        regions=view.regions(),
        appearance=appearance if appearance is not None else UNSET,
        bom=view.bom(),
        fonts=view.fonts(),
        diagnostics=_diagnostics(view, [row.key for row in rows]),
    )


def _diagnostics(view: FabView, keys: Sequence[str]) -> tuple[FabDiagnostic, ...]:
    scopes = (*keys, *PART_SCOPES)
    return tuple(chain.from_iterable(view.diagnostics(scope=scope) for scope in scopes))


def stated_context(view: FabView) -> FabViewContext:
    """The view's context as its dump's header states it: the switches, the
    options it draws with, the board inputs, the output-time strings its
    Texts draw and the producer."""

    from altium_monkey.fab.view.component_parts import settings

    context = view._context
    rules, panel = settings(view)
    project = _project(view)
    return FabViewContext(
        geometry=context.geometry,
        copies=context.copies,
        variant=context.variant,
        variations=context.variations,
        options=_options(view),
        project=project if project is not None else UNSET,
        bom_rules=rules,
        panel=panel,
        output_strings=_output_strings(view),
        producer=FabProducer(language="python", version=altium_monkey.__version__),
    )


def _options(view: FabView) -> FabViewOptions:
    """The options the view draws with: the draw stage's, then the
    context's."""

    draw, context = view._draw, view._context
    return FabViewOptions(
        mask_shapes_without_region=draw._mask_shapes_without_region,
        backdrill_start_lands=draw._backdrill_start_lands,
        keepout_texts=draw._keepout_texts,
        omit_drilled_away_inner_lands=draw._omit_drilled_away_inner_lands,
        font_policy=draw._font_policy,
        code39_table=draw._barcode_renderer._altium_code39_table,
        merge_net_ties=context.merge_net_ties,
        board_edge_rout_tool=context.board_edge_rout_tool,
        degenerate_strokes=context.degenerate_strokes,
        hidden_component_texts=context.hidden_component_texts,
        unconnected_inner_lands=context.unconnected_inner_lands,
        outline_arcs=context.outline_arcs,
        edge_cutouts=context.edge_cutouts,
    )


def _project(view: FabView) -> FabProject | None:
    """The board's project, its parameters and its variant, where the
    board inputs name one."""

    from altium_monkey.fab.view.component_parts import view_variant

    inputs = view._context.inputs
    if inputs is None or inputs.project is None:
        return None
    allows = view._part("variant", view_variant)[0].allows_fabrication
    return FabProject(
        file_name=inputs.project.name,
        parameters=tuple(
            FabParameter(name=name, value=value)
            for name, value in inputs.project_parameters.items()
        ),
        variant=inputs.variant if inputs.variant is not None else UNSET,
        variant_allows_fabrication=allows if allows is not None else UNSET,
    )


def _output_strings(view: FabView) -> FabOutputStrings:
    """The output-time strings the board's own Texts draw, as the context
    resolves them: a per-layer string for each layer key whose Texts name it
    (a virtual key's from its base layer's Texts), the others once, from the
    first such key. A key the context names no strings for draws the draw
    stage's default strings."""

    inputs = view._context.inputs
    moment = inputs.output_moment if inputs is not None else None
    return FabOutputStrings(
        moment=(
            moment.replace(tzinfo=None).isoformat(timespec="seconds")
            if moment is not None
            else UNSET
        ),
        strings=_strings(view),
    )


def _strings(view: FabView) -> tuple[FabOutputString, ...]:
    by_key = view._context.output_strings
    default = view._draw._default_output_strings
    if not by_key and default is None:
        return ()
    named = named_output_strings(view._draw._pcbdoc)
    found: list[FabOutputString] = []
    seen: set[str] = set()
    for row in view.layers():
        strings = by_key.get(row.key, default)
        base = row.base if isinstance(row.base, str) else row.key
        drawn = named.get(base, frozenset())
        if strings is not None and drawn:
            found.extend(_key_strings(row.key, strings, drawn, seen))
    return tuple(found)


def _key_strings(
    key: str, strings: PcbFabOutputStrings, drawn: frozenset[str], seen: set[str]
) -> list[FabOutputString]:
    """The strings one layer key's Texts name: the per-layer ones for this
    key, the others where no key stated them before (``seen``)."""

    found: list[FabOutputString] = []
    for name, attribute, per_layer in OUTPUT_STRINGS:
        value = getattr(strings, attribute)
        if value is None or name.lower() not in drawn:
            continue
        if per_layer:
            found.append(FabOutputString(name=name, layer_key=key, value=value))
        elif name not in seen:
            seen.add(name)
            found.append(FabOutputString(name=name, value=value))
    return found


def named_output_strings(document: AltiumPcbDoc) -> dict[str, frozenset[str]]:
    """The output-time strings the board's Texts name, in lower case, by
    the token of each Text's layer."""

    found: dict[str, set[str]] = {}
    for text in document.texts:
        content = str(getattr(text, "text_content", "") or "").lower()
        names = {
            name.lower() for name, _, _ in OUTPUT_STRINGS if name.lower() in content
        }
        if not names:
            continue
        try:
            token = text.layer_ref().token
        except (KeyError, ValueError):
            # A Text on no layer the board names draws on no output.
            continue
        found.setdefault(token, set()).update(names)
    return {token: frozenset(names) for token, names in found.items()}


def write_fab_view(
    view: FabView, path: str | PathLike[str], layers: Sequence[str] | None = None
) -> None:
    """Write the view's dump (``FabView.to_json``) to ``path``, replacing a
    file already there.

    Raises ``GeneratedSchemaDecodeError`` when the dump does not pass the
    generated schema (nothing is written), and ``OSError`` when the file
    cannot be written."""

    encoded = view.to_json(layers)
    Path(path).write_bytes(encoded)


def decode_fab_view(data: bytes | str) -> FabViewA0:
    """The dump the contract's JSON bytes or text holds.

    Raises ``GeneratedSchemaDecodeError`` when the payload does not pass the
    generated schema."""

    # codec: JSON text is UTF-8
    raw = data.encode("utf-8") if isinstance(data, str) else data
    value = GeneratedStructuralCodec().decode(FAB_VIEW_SCHEMA, raw)
    if not isinstance(value, FabViewA0):
        raise TypeError(f"the codec read {type(value).__name__}, not FabViewA0")
    return value


def read_fab_view(path: str | PathLike[str]) -> FabViewA0:
    """The dump the contract's JSON at ``path`` holds.

    Raises ``GeneratedSchemaDecodeError`` when the file does not pass the
    generated schema, and ``OSError`` when it cannot be read."""

    return decode_fab_view(Path(path).read_bytes())


__all__ = [
    "FAB_VIEW_SCHEMA",
    "OUTPUT_STRINGS",
    "PART_SCOPES",
    "decode_fab_view",
    "fab_view_dump",
    "named_output_strings",
    "read_fab_view",
    "stated_context",
    "step_data",
    "write_fab_view",
]
