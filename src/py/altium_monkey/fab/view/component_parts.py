"""A Fab view's components (``components()``, contract 2.14): each part
the view places, the board's own then each copy's in Altium's Pick and Place
copy order, as the view's variant use resolves it (``resolve_variant``).

A component's pins name their pads' owners and nets through the reader's
own lookup, so the view's queries, which name only the owners their items
name, read the same records.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from msgspec import UNSET, UnsetType

from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.altium_text_semantics import altium_name_key
from altium_monkey.fab.view.normalize import coordinate_nm
from altium_monkey.fab.view.normalize import given
from altium_monkey.fab.view.normalize import round_nm
from altium_monkey.fab.view.units import pcb_mils_to_nm
from altium_monkey.fab_view_contracts.generated import (
    FabBomLine,
    FabBomRules,
    FabComponent,
    FabComponentKind,
    FabComponentPin,
    FabMount,
    FabPackage,
    FabPanelOptions,
    FabParameter,
)
from altium_monkey.geom.generated import GeomAffine2D

if TYPE_CHECKING:
    from altium_monkey.fab.board_inputs import BoardInputs
    from altium_monkey.fab.bom import FabBomComponent
    from altium_monkey.fab.view.embedded_boards import PcbBoardOccurrence
    from altium_monkey.fab.view.normalize import SourceIds
    from altium_monkey.altium_record_pcb__pad import AltiumPcbPad
    from altium_monkey.fab.view.pcb_fab_view import (
        ComponentOccurrence,
        PcbComponentPlacement,
        PcbFabDiagnostic,
        PcbFabView,
    )
    from altium_monkey.fab.view.queries import FabView

# Altium's component kinds (Components6 ``COMPONENTKIND``) by their names.
_COMPONENT_KINDS: dict[int, FabComponentKind] = {
    0: "standard",
    1: "mechanical",
    2: "graphical",
    3: "net_tie_bom",
    4: "net_tie",
    5: "standard_no_bom",
    6: "jumper",
}
# The parameters a component's comment falls back to, as Altium's Pick and
# Place reads them, in order.
_COMMENT_PARAMETERS = ("value", "Value", "comment", "Comment")


def _component_comment(document: AltiumPcbDoc, index: int, record: object) -> str:
    """A component's comment as Altium's Pick and Place writes it: its last
    comment Text, else its value or comment parameter."""

    comment = document._pick_place_index().comments.get(index)
    if comment is not None:
        return comment
    parameters = getattr(record, "parameters", None) or {}
    for name in _COMMENT_PARAMETERS:
        value = parameters.get(name)
        if value not in (None, ""):
            return str(value)
    return ""


VARIANT_UNKNOWN = "variant_unknown"
VARIANT_ALTERNATE_PART_AS_BOARD = "variant_alternate_part_as_board"
VARIANT_KIND_UNKNOWN = "variant_kind_unknown"
BOM_KEYWORD_UNKNOWN = "bom_keyword_unknown"
COPY_DESIGNATOR_COLLISION = "copy_designator_collision"
COPY_DESIGNATOR_FORMAT_NOT_DISTINCT = "copy_designator_format_not_distinct"
_FORMAT_KEYWORD = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")
_TRAILING_INDEX = re.compile(r"^(.*?)(\d+)$")


@dataclass(frozen=True, slots=True)
class _Variant:
    """The output's variant as the components take it: whether it allows
    fabrication outputs (None without a named variant of the project), the
    ``SOURCEUNIQUEID`` of each part it leaves out and each part's varied
    parameters (by designator, without case) where the output applies it,
    and every project variant with the parts it leaves out, in project
    order."""

    allows_fabrication: bool | None
    not_fitted: frozenset[str]
    parameters: Mapping[str, Mapping[str, str]]
    fitting: tuple[tuple[str, frozenset[str]], ...]
    # Each variation row's UniqueId (``altium_name_key``) by its designator,
    # without case.
    row_ids: Mapping[str, str] = field(default_factory=dict)


def _row_value(row: Mapping[str, object], name: str) -> object | None:
    """A variation row's field by name, without case; a repeated field's
    last value, as Altium reads it."""

    wanted = name.casefold()
    for key, value in reversed(tuple(row.items())):
        if str(key).casefold() == wanted:
            return value
    return None


def _not_fitted(data: Mapping[str, object]) -> frozenset[str]:
    """The parts a project variant leaves out: the ``UniqueId`` of each
    admitted Not Fitted variation (Kind 1, Altium's not-fitted kind), which
    Altium matches against the component's ``SOURCEUNIQUEID`` without case
    (``altium_name_key``)."""

    rows = data.get("admitted_variations", [])
    if not isinstance(rows, list):
        return frozenset()
    return frozenset(
        altium_name_key(str(_row_value(row, "UniqueId") or ""))
        for row in rows
        if isinstance(row, Mapping) and str(_row_value(row, "Kind") or "") == "1"
    )


def _varied_parameters(
    parameters: Sequence[FabParameter],
    comment: str,
    description: str,
    overrides: Mapping[str, str],
) -> tuple[list[FabParameter], str, str]:
    """A component's parameters, comment and description with a variant's
    parameter variations applied: each named parameter takes the variant's
    value (names matched without case); a ``Comment`` variation sets the
    comment and a ``Description`` one the description, a value ``=Name``
    reading that parameter as the variant gives it, else as the part has it."""

    wanted = {name.casefold(): value for name, value in overrides.items()}
    varied = [
        FabParameter(name=item.name, value=wanted.get(item.name.casefold(), item.value))
        for item in parameters
    ]
    held = {item.name.casefold(): item.value for item in varied}

    def resolved(value: str) -> str:
        if not value.startswith("="):
            return value
        source = value[1:].casefold()
        return wanted.get(source, held.get(source, value))

    if "comment" in wanted:
        comment = resolved(wanted["comment"])
    if "description" in wanted:
        description = resolved(wanted["description"])
    return varied, comment, description


def resolve_variant(
    inputs: BoardInputs | None, fabrication: bool
) -> tuple[_Variant, list[PcbFabDiagnostic]]:
    """The variant as the components take it (contract 2.14): each project
    variant's not-fitted parts, and, for a named variant the view applies,
    its not-fitted parts and parameter values. With ``fabrication`` a
    variant that does not allow fabrication outputs is drawn as for no
    variant, as Altium draws it. Its notes beside it."""

    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic

    name = inputs.variant if inputs is not None else None
    project: dict[str, dict] = {}
    if inputs is not None and inputs.project is not None:
        from altium_monkey.altium_prjpcb import AltiumPrjPcb

        try:
            project = AltiumPrjPcb(inputs.project).variants
        except Exception:  # noqa: BLE001 - the board is still drawn
            project = {}
    fitting = tuple((variant, _not_fitted(data)) for variant, data in project.items())
    if name is None:
        return _Variant(None, frozenset(), {}, fitting), []
    data = project.get(name)
    if data is None:
        return _Variant(None, frozenset(), {}, fitting), [
            PcbFabDiagnostic(
                VARIANT_UNKNOWN,
                "warning",
                f"variant {name} is not a variant of the board's project: "
                "the board is drawn as for no variant",
                None,
                None,
            )
        ]
    allows = bool(data.get("allow_fabrication", False))
    if fabrication and not allows:
        return _Variant(allows, frozenset(), {}, fitting), []
    rows = data.get("admitted_variations", [])
    notes = [note for note in map(_variation_note, rows) if note is not None]
    overrides = {
        str(designator).casefold(): dict(values)
        for designator, values in dict(data.get("parameter_overrides", {})).items()
    }
    row_ids = {
        str(_row_value(row, "Designator") or "").casefold(): altium_name_key(
            str(_row_value(row, "UniqueId") or "")
        )
        for row in rows
        if isinstance(row, Mapping)
    }
    return _Variant(allows, _not_fitted(data), overrides, fitting, row_ids), notes


def _variation_note(row: Mapping[str, object]) -> PcbFabDiagnostic | None:
    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic

    kind = str(_row_value(row, "Kind") or "")
    if kind == "2":
        return PcbFabDiagnostic(
            VARIANT_ALTERNATE_PART_AS_BOARD,
            "info",
            f"variation {_row_value(row, 'Designator') or ''} (alternate "
            f"part {_row_value(row, 'AlternatePart') or ''}) keeps the "
            "board's part, with its parameter variations",
            None,
            None,
        )
    if kind not in ("0", "1"):
        return PcbFabDiagnostic(
            VARIANT_KIND_UNKNOWN,
            "warning",
            f"variation {_row_value(row, 'Designator') or ''} (Kind {kind}) "
            "is of a kind Altium does not define: its part stays fitted "
            "as the board holds it",
            None,
            None,
        )
    return None


def pnp_copies(
    copies: Sequence[tuple[PcbBoardOccurrence, object]],
) -> list[PcbBoardOccurrence]:
    """The board's copies in Altium's Pick and Place order: by array
    record, then column, then row."""

    return sorted(
        (occurrence for occurrence, _ in copies),
        key=lambda item: (item.record_index, item.column, item.row),
    )


@dataclass(frozen=True, slots=True)
class ComponentRecord:
    """One component the view places: its occurrence item (or its
    placement from the records alone), its board, the copy that brings it
    (None for the board's own), the copy's placement and the child step of
    a copy's board."""

    item: ComponentOccurrence | PcbComponentPlacement
    document: AltiumPcbDoc
    copy: str | None
    to_panel: GeomAffine2D | None
    child: PcbBoardOccurrence | None = None


@dataclass(frozen=True, slots=True)
class ComponentsPart:
    """The view's component records, the board's own then each copy's in
    Pick and Place copy order, and each board's occurrence notes (each
    child board's once)."""

    records: tuple[ComponentRecord, ...]
    own_notes: tuple[PcbFabDiagnostic, ...]
    copy_notes: tuple[tuple[int, PcbFabDiagnostic], ...] = field(default=())


def components_part(view: FabView) -> ComponentsPart:
    """Every component occurrence the draw places (``flatten``)."""

    from altium_monkey.fab.view.embedded_boards import (
        child_board_view,
    )

    draw: PcbFabView = view._draw
    occurrences = draw._component_occurrences()
    records = [
        ComponentRecord(item, draw._pcbdoc, None, None) for item in occurrences.items
    ]
    relayed: set[int] = set()
    copy_notes: list[tuple[int, PcbFabDiagnostic]] = []
    for occurrence in pnp_copies(view._copies()):
        child = child_board_view(draw, occurrence)
        if child is None:
            continue
        child_occurrences = child._component_occurrences()
        if id(child._pcbdoc) not in relayed:
            relayed.add(id(child._pcbdoc))
            copy_notes.extend(
                (len(records), note) for note in child_occurrences.diagnostics
            )
        records.extend(
            ComponentRecord(
                item, child._pcbdoc, occurrence.id, occurrence.to_panel, occurrence
            )
            for item in child_occurrences.items
        )
    return ComponentsPart(tuple(records), occurrences.diagnostics, tuple(copy_notes))


def placements_part(view: FabView) -> ComponentsPart:
    """Every component the draw places (``flatten``), each placed from its
    records alone (``PcbFabView._component_placements``): no layer drawn,
    every component kept."""

    from altium_monkey.fab.view.embedded_boards import child_board_view

    draw: PcbFabView = view._draw
    placements = draw._component_placements()
    records = [
        ComponentRecord(item, draw._pcbdoc, None, None) for item in placements.items
    ]
    relayed: set[int] = set()
    copy_notes: list[tuple[int, PcbFabDiagnostic]] = []
    for occurrence in pnp_copies(view._copies()):
        child = child_board_view(draw, occurrence)
        if child is None:
            continue
        child_placements = child._component_placements()
        if id(child._pcbdoc) not in relayed:
            relayed.add(id(child._pcbdoc))
            copy_notes.extend(
                (len(records), note) for note in child_placements.diagnostics
            )
        records.extend(
            ComponentRecord(
                item, child._pcbdoc, occurrence.id, occurrence.to_panel, occurrence
            )
            for item in child_placements.items
        )
    return ComponentsPart(tuple(records), placements.diagnostics, tuple(copy_notes))


def _record_pins(
    item: ComponentOccurrence | PcbComponentPlacement,
) -> list[tuple[str, AltiumPcbPad]]:
    """A component's pins in order, each its name and its pad: an
    occurrence's joined pins, or a placement's pads (an empty pad
    designator is pin 0, as Altium serializes it)."""

    from altium_monkey.fab.view.pcb_fab_view import PcbComponentPlacement

    if isinstance(item, PcbComponentPlacement):
        return [(pad.designator if pad.designator else "0", pad) for pad in item.pads]
    return [(pin.number, pin.source_pad) for pin in item.pins]


# A pin's owner and net, by the owner id its pad has, as a reader names them.
type PinOwner = Callable[[str], tuple[str | UnsetType, str | UnsetType]]


def stated_component(
    record: ComponentRecord,
    ids: SourceIds,
    variant: _Variant,
    pin_owner: PinOwner,
    *,
    by_designator: bool,
) -> FabComponent:
    """A component as the view places it: its pins in order (each its
    pad's owner and net by ``pin_owner``, its index as its package pin),
    its comment, description and parameters with its variant's variations
    (``by_designator``: Altium's Pick and Place, by designator; else as its
    PcbDoc BOM, only where the variation's UniqueId is the part's), fitted
    and its variants (a copy's stay fitted: its child board has no
    variations of its own in the panel's project)."""

    item, document, copy, to_panel = (
        record.item,
        record.document,
        record.copy,
        record.to_panel,
    )
    source = item.source_object
    prefix = f"{copy}/" if copy is not None else ""
    placement, center = _placed_component(item, document, to_panel)
    pins: list[FabComponentPin] = []
    mounts: set[FabMount] = set()
    for number, (name, pad) in enumerate(_record_pins(item)):
        ref = ids.ref(pad)
        owner, net = (
            pin_owner(f"{prefix}{ref[0]}.{ref[1]}")
            if ref is not None
            else (UNSET, UNSET)
        )
        pins.append(
            FabComponentPin(name=name, owner=owner, net=net, package_pin=number)
        )
        mounts.add("through_hole" if pad.hole_size > 0 else "smd")
    comment = _component_comment(document, item.ordinal, source)
    description = str(source.description or "")
    raw_rows = source.parameter_rows or tuple(
        (str(name), str(value)) for name, value in (source.parameters or {}).items()
    )
    parameters = [
        FabParameter(name=str(name), value=str(value)) for name, value in raw_rows
    ]
    fitted, variants = True, []
    if copy is None:
        fitted, variants, parameters, comment, description = _fitted(
            item, variant, parameters, comment, description, by_designator
        )
    return FabComponent(
        id=f"{prefix}component.{item.ordinal}",
        designator=item.designator.strip(),
        # A designator of spaces is listed as saved: Altium's Pick and
        # Place and BOM write it so (contract 2.14).
        output_designator=(
            item.designator
            if item.designator and not item.designator.strip()
            else UNSET
        ),
        unique_id=str(getattr(source, "unique_id", "") or "") or UNSET,
        footprint=item.footprint,
        comment=comment or UNSET,
        description=description or UNSET,
        copy=given(copy),
        side=item.side,
        placement=placement,
        rotation=round_nm(float(source.get_rotation_degrees()) * 1000.0),
        center=coordinate_nm(center),
        height=int(item.height_nm),
        saved_height=int(item.saved_height_nm),
        # As Altium's IPC-2581 writes it: below the board when negative.
        standoff=int(item.standoff_nm),
        placement_layer=(
            item.placement_layer_ref.token
            if item.placement_layer_ref is not None
            else UNSET
        ),
        kind=_COMPONENT_KINDS.get(int(source.component_kind), "standard"),
        fitted=fitted,
        variants=tuple(variants),
        mount=(mounts.pop() if len(mounts) == 1 else "mixed") if mounts else "none",
        parameters=tuple(parameters),
        pins=tuple(pins),
    )


def _placed_component(
    item: ComponentOccurrence | PcbComponentPlacement,
    document: AltiumPcbDoc,
    to_panel: GeomAffine2D | None,
) -> tuple[GeomAffine2D, tuple[float, float]]:
    """A component's placement and its pick-and-place centre, on the panel
    for a copy."""

    placement = item.local_to_board
    x_mils, y_mils = document._pick_place_index().centre_mils(item.ordinal)
    center = (float(pcb_mils_to_nm(x_mils)), float(pcb_mils_to_nm(y_mils)))
    if to_panel is not None:
        placement = to_panel.compose(placement)
        center = (
            to_panel.a * center[0] + to_panel.c * center[1] + to_panel.tx,
            to_panel.b * center[0] + to_panel.d * center[1] + to_panel.ty,
        )
    return placement, center


def _fitted(
    item: ComponentOccurrence | PcbComponentPlacement,
    variant: _Variant,
    parameters: list[FabParameter],
    comment: str,
    description: str,
    by_designator: bool,
) -> tuple[bool, list[str], list[FabParameter], str, str]:
    """A board's own part under the variant: fitted, the variants that fit
    it, and its parameters, comment and description with its variations."""

    raw = getattr(item.source_object, "raw_record", None) or {}
    unique_id = altium_name_key(str(raw.get("SOURCEUNIQUEID", "") or ""))
    fitted = unique_id not in variant.not_fitted
    variants = [
        name for name, not_fitted in variant.fitting if unique_id not in not_fitted
    ]
    key = item.designator.strip().casefold()
    overrides = variant.parameters.get(key)
    if overrides and (by_designator or variant.row_ids.get(key) == unique_id):
        parameters, comment, description = _varied_parameters(
            parameters, comment, description, overrides
        )
    return fitted, variants, parameters, comment, description


def component_bases(view: FabView) -> tuple[FabComponent, ...]:
    """The view's components before their listed designators and packages,
    from their drawn occurrences (``stated_bases``)."""

    return stated_bases(view, view._components_part().records)


def placed_bases(view: FabView) -> tuple[FabComponent, ...]:
    """The view's components before their listed designators, from their
    records alone (``placements_part``, ``stated_bases``)."""

    return stated_bases(view, view._placements_part().records)


def stated_bases(
    view: FabView, records: Sequence[ComponentRecord]
) -> tuple[FabComponent, ...]:
    """Components before their listed designators and packages: each pin
    naming its pad's owner and the owner's net (the owner records, not
    ``owners()``), parameters varied by the context's ``variations``
    (``designator`` as Altium's Pick and Place, else as its PcbDoc BOM)."""

    from altium_monkey.fab.view.normalize import source_ids

    variant, _ = view._part("variant", view_variant)
    nets = {item.id: item.net for item in view._owner_records()}

    def pin_owner(owner: str) -> tuple[str | UnsetType, str | UnsetType]:
        return (owner, nets[owner]) if owner in nets else (UNSET, UNSET)

    ids = source_ids(view._draw)
    by_designator = view._context.variations == "designator"
    return tuple(
        stated_component(record, ids, variant, pin_owner, by_designator=by_designator)
        for record in records
    )


def view_variant(view: FabView) -> tuple[_Variant, tuple[PcbFabDiagnostic, ...]]:
    """The variant as the view's components take it (``resolve_variant``),
    and its notes."""

    variant, notes = resolve_variant(
        view._context.inputs, view._context.variant == "fabrication"
    )
    return variant, tuple(notes)


def variant_parameter_overrides_for(
    view: FabView, component_id: str
) -> Mapping[str, str] | None:
    """Active variant parameter overrides applying to one own component_id,
    respecting FabVariantUse and FabVariations (including parameters absent on PcbDoc)."""
    if not component_id.startswith("component."):
        return None
    suffix = component_id[len("component.") :]
    if not suffix.isdigit():
        return None
    ordinal = int(suffix)
    variant, _ = view._part("variant", view_variant)
    if not variant.parameters:
        return None
    by_designator = view._context.variations == "designator"
    for record in view._placements_part().records:
        if record.copy is not None or record.item.ordinal != ordinal:
            continue
        key = record.item.designator.strip().casefold()
        overrides = variant.parameters.get(key)
        if not overrides:
            return None
        raw = getattr(record.item.source_object, "raw_record", None) or {}
        unique_id = altium_name_key(str(raw.get("SOURCEUNIQUEID", "") or ""))
        if by_designator or variant.row_ids.get(key) == unique_id:
            return overrides
        return None
    return None


def listed_designators(
    view: FabView,
) -> tuple[Mapping[str, str], tuple[PcbFabDiagnostic, ...]]:
    """Each drawn component's listed designator where it is not its own
    (``output_designators``), and the copy designators' notes."""

    return _listed(view, view._part("component_bases", component_bases))


def placed_designators(
    view: FabView,
) -> tuple[Mapping[str, str], tuple[PcbFabDiagnostic, ...]]:
    """``listed_designators`` of the components placed from their records."""

    return _listed(view, view._part("placed_bases", placed_bases))


def _listed(
    view: FabView, bases: Sequence[FabComponent]
) -> tuple[Mapping[str, str], tuple[PcbFabDiagnostic, ...]]:
    _, panel = settings(view)
    listed, notes = output_designators(bases, pnp_copies(_copy_profiles(view)), panel)
    return listed, tuple(notes)


def component_notes(view: FabView) -> tuple[PcbFabDiagnostic, ...]:
    """The components' notes: the variant's, each board's components', each
    copy's in copy order, then the copy designators'."""

    part = view._components_part()
    return (
        *view._part("variant", view_variant)[1],
        *part.own_notes,
        *(note for _, note in part.copy_notes),
        *view._part("designators", listed_designators)[1],
    )


def placed_notes(view: FabView) -> tuple[PcbFabDiagnostic, ...]:
    """``component_notes`` of the components placed from their records."""

    part = view._placements_part()
    return (
        *view._part("variant", view_variant)[1],
        *part.own_notes,
        *(note for _, note in part.copy_notes),
        *view._part("placed_designators", placed_designators)[1],
    )


def settings(view: FabView) -> tuple[FabBomRules, FabPanelOptions]:
    """The BOM rules and panel options the view lists components by: its
    output's own (the view's context), else Altium's."""

    from altium_monkey.fab.bom import altium_bom_rules

    context = view._context
    rules = context.bom_rules if context.bom_rules is not None else altium_bom_rules()
    panel = context.panel if context.panel is not None else FabPanelOptions()
    return rules, panel


@dataclass(frozen=True, slots=True)
class PackagesPart:
    packages: tuple[FabPackage, ...]
    assigned: Mapping[str, str]
    notes: tuple[PcbFabDiagnostic, ...]


def packages_part(view: FabView) -> PackagesPart:
    """One package per footprint (``package_table``) over every component,
    owner and padstack."""

    from altium_monkey.fab.view.package_parts import package_table

    from altium_monkey.fab.view.pcb_fab_view import ComponentOccurrence

    records = view._components_part().records
    bases = view._part("component_bases", component_bases)
    # The drawn records' items are occurrences, whose pins the table reads.
    occurrences = {
        base.id: record.item
        for base, record in zip(bases, records)
        if isinstance(record.item, ComponentOccurrence)
    }
    documents = {base.id: record.document for base, record in zip(bases, records)}
    copper = {
        layer.key: layer.copper_index
        for layer in view.layers()
        if isinstance(layer.copper_index, int)
    }
    from altium_monkey.fab.view.package_parts import PinSources
    from altium_monkey.fab.view.package_pins import pin_sources

    drilled = any(
        pin.hole is not None for item in occurrences.values() for pin in item.pins
    )
    sources = (
        pin_sources(view._draw, drilled, view._context.output_strings)
        if occurrences
        else PinSources()
    )
    packages, assigned, notes = package_table(
        bases, view.owners(), view.padstacks(), occurrences, documents, copper, sources
    )
    return PackagesPart(tuple(packages), assigned, tuple(notes))


def placed_components(view: FabView) -> tuple[FabComponent, ...]:
    """The view's components placed from their records alone, each with
    its listed designator under the copy-designator format, but no package:
    what ``components()`` answers less the package table and the drawn pins
    (copper, holes and mask openings), which Pick and Place does not read."""

    return _with_designators(
        view._part("placed_bases", placed_bases),
        view._part("placed_designators", placed_designators)[0],
    )


def _with_designators(
    bases: Sequence[FabComponent], listed: Mapping[str, str]
) -> tuple[FabComponent, ...]:
    import msgspec

    return tuple(
        msgspec.structs.replace(
            base, output_designator=listed.get(base.id, base.output_designator)
        )
        if base.id in listed
        else base
        for base in bases
    )


def view_components(view: FabView) -> tuple[FabComponent, ...]:
    """The view's components from their drawn occurrences, each with its
    listed designator and its package."""

    part = view._packages_part()
    packages = {package.id: package for package in part.packages}
    drawn = _with_designators(
        view._part("component_bases", component_bases),
        view._part("designators", listed_designators)[0],
    )
    return tuple(
        _in_package(component, packages[part.assigned[component.id]])
        if component.id in part.assigned
        else component
        for component in drawn
    )


def _in_package(component: FabComponent, package: FabPackage) -> FabComponent:
    """A component with its package, each pin numbered by its place in the
    package's pins (``FabComponentPin.package_pin``): the k-th pin of a name
    in the component is the k-th of that name in the package, as Altium's
    IPC-2581 names a component's pin by its package pin. A pin its package
    lists no k-th of keeps its own place."""

    import msgspec

    places: dict[str, list[int]] = {}
    for index, pin in enumerate(package.pins):
        places.setdefault(pin.name, []).append(index)
    seen: dict[str, int] = {}
    pins: list[FabComponentPin] = []
    for pin in component.pins:
        k = seen.get(pin.name, 0)
        seen[pin.name] = k + 1
        found = places.get(pin.name, [])
        number = found[k] if k < len(found) else pin.package_pin
        pins.append(msgspec.structs.replace(pin, package_pin=number))
    return msgspec.structs.replace(component, package=package.id, pins=tuple(pins))


@dataclass(frozen=True, slots=True)
class BomPart:
    lines: tuple[FabBomLine, ...]
    notes: tuple[PcbFabDiagnostic, ...]


def bom_part(view: FabView) -> BomPart:
    """The BOM lines of the view's components (``bom_table``) and its
    notes. The package table is read only where the rules name a
    component's package (``$Package``)."""

    from altium_monkey.fab.bom import _names_package

    rules, panel = settings(view)
    records = view._placements_part().records
    names: dict[str, str] = {}
    components = view.placements()
    if _names_package(rules):
        records = view._components_part().records
        components = view.components()
        names = {package.id: package.name for package in view.packages()}
    occurrences = {item.id: record.item for item, record in zip(components, records)}
    lines, notes = bom_table(components, names, rules, panel, occurrences)
    return BomPart(tuple(lines), tuple(notes))


def _copy_profiles(view: FabView) -> Sequence[tuple[PcbBoardOccurrence, object]]:
    from altium_monkey.fab.view.embedded_boards import board_copy_profiles

    return board_copy_profiles(view._draw)


def _copy_designator(
    template: str, designator: str, occurrence: PcbBoardOccurrence, index: int
) -> str:
    """A copy's component designator under a copy-designator format
    (decision 12): ``$Component``, ``$ComponentPrefix`` and ``$ComponentIndex``
    (the designator's trailing digits and what comes before them),
    ``$CopyIndex`` (1 up in Pick and Place order), ``$CopyRow``,
    ``$CopyColumn`` (1 up from the array's origin corner), ``$CopyAlpha`` (A to
    Z, then AA), ``$ArrayIndex`` (the array's record, 1 up) and ``$BoardName``
    (the child's file stem). Other text, an unknown keyword included, stays as
    written."""

    match = _TRAILING_INDEX.match(designator)
    prefix, number = (match.group(1), match.group(2)) if match else (designator, "")
    values = {
        "Component": designator,
        "ComponentPrefix": prefix,
        "ComponentIndex": number,
        "CopyIndex": str(index),
        "CopyRow": str(occurrence.row + 1),
        "CopyColumn": str(occurrence.column + 1),
        "CopyAlpha": _alpha(index),
        "ArrayIndex": str(occurrence.record_index + 1),
        "BoardName": occurrence.child_path.stem,
    }
    return _FORMAT_KEYWORD.sub(
        lambda found: values.get(found.group(1), found.group(0)), template
    )


def _alpha(index: int) -> str:
    """1 is A, 26 is Z, 27 is AA."""

    letters = ""
    while index > 0:
        index, remainder = divmod(index - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return letters


def output_designators(
    components: Sequence[FabComponent],
    copies: Sequence[PcbBoardOccurrence],
    panel: FabPanelOptions,
) -> tuple[dict[str, str], list[PcbFabDiagnostic]]:
    """Each component's listed designator under a copy-designator format,
    where it is not its own: a copy's from the format's keywords, every
    listed one collision-checked in listing order (the board's own, then
    each copy's, ``copies`` in Pick and Place order), a taken name getting
    the first free ``~<n>``. ``same`` lists every component under its own
    designator, unchecked."""

    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic

    notes: list[PcbFabDiagnostic] = []
    listed_names: dict[str, str] = {}
    template = panel.copy_designators
    if template == "same":
        return listed_names, notes
    if not any(name.startswith("Copy") for name in _FORMAT_KEYWORD.findall(template)):
        notes.append(
            PcbFabDiagnostic(
                COPY_DESIGNATOR_FORMAT_NOT_DISTINCT,
                "warning",
                f"copy designator format {template} has no $Copy keyword",
                None,
                None,
            )
        )
    by_id = {occurrence.id: occurrence for occurrence in copies}
    order = {copy_id: index for index, copy_id in enumerate(by_id, start=1)}
    taken: dict[str, str] = {}
    for component in components:
        copy = component.copy if isinstance(component.copy, str) else None
        listed = component.designator
        if copy is not None and copy in by_id:
            listed = _copy_designator(
                template, component.designator, by_id[copy], order[copy]
            )
        if listed in taken:
            renamed = next(
                f"{listed}~{n}"
                for n in range(2, len(taken) + 3)
                if f"{listed}~{n}" not in taken
            )
            notes.append(
                PcbFabDiagnostic(
                    COPY_DESIGNATOR_COLLISION,
                    "warning",
                    f"{renamed} renames {component.id}: {listed} is taken "
                    f"by {taken[listed]}",
                    None,
                    None,
                )
            )
            listed = renamed
        taken[listed] = component.id
        if listed != component.designator:
            listed_names[component.id] = listed
    return listed_names, notes


def bom_table(
    components: Sequence[FabComponent],
    packages: Mapping[str, str],
    rules: FabBomRules,
    panel: FabPanelOptions,
    occurrences: Mapping[str, ComponentOccurrence | PcbComponentPlacement],
) -> tuple[list[FabBomLine], list[PcbFabDiagnostic]]:
    """The BOM lines (``bom_lines``): the board's own components and, with
    ``copies_in_bom``, the copies', each with its package's name; and a
    warning for each keyword that names nothing."""

    from altium_monkey.fab.bom import bom_lines
    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic

    counted = [
        component
        for component in components
        if panel.copies_in_bom or component.copy is UNSET
    ]
    result = bom_lines(
        [bom_component(component, packages, occurrences) for component in counted],
        rules,
    )
    notes = [
        PcbFabDiagnostic(
            BOM_KEYWORD_UNKNOWN,
            "warning",
            f"BOM keyword ${name} names no component property or parameter",
            None,
            None,
        )
        for name in result.unknown_keywords
    ]
    return list(result.lines), notes


def bom_component(
    component: FabComponent,
    packages: Mapping[str, str],
    occurrences: Mapping[str, ComponentOccurrence | PcbComponentPlacement],
) -> FabBomComponent:
    """One component as the BOM reads it, its record's library fields."""

    from pathlib import PureWindowsPath

    from altium_monkey.fab.bom import FabBomComponent

    record = getattr(occurrences[component.id].source_object, "raw_record", None) or {}
    library = str(record.get("SOURCEFOOTPRINTLIBRARY", "") or "").strip()
    return FabBomComponent(
        id=component.id,
        fitted=component.fitted,
        design_item_id=str(record.get("SOURCELIBREFERENCE", "") or "").strip(),
        library_name=PureWindowsPath(library.replace("/", "\\")).name,
        footprint=component.footprint,
        package=packages.get(component.package, "")
        if isinstance(component.package, str)
        else "",
        footprint_description=str(record.get("FOOTPRINTDESCRIPTION", "") or ""),
        description=component.description
        if isinstance(component.description, str)
        else "",
        comment=component.comment if isinstance(component.comment, str) else "",
        parameters=tuple(component.parameters),
    )
