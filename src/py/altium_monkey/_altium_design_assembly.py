"""``AltiumDesign.to_pnp`` and ``to_bom(use_pcb_data=True)`` from a board's
Fab view: its components placed from their records, the variant applied,
Pick and Place's parameter variations by designator and the BOM's by
UniqueId, as Altium's Pick and Place and PcbDoc BOM take them.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from msgspec import UNSET

from .altium_pnp_position import (
    PNP_POSITION_MODE_COMPONENT_ORIGIN,
    PnpPositionMode,
)
from .altium_text_semantics import altium_name_key
from .fab_view_contracts.generated import FabBomRules

if TYPE_CHECKING:
    from .altium_netlist_model import NetlistComponent, PnpEntry
    from .altium_pcbdoc import AltiumPcbDoc
    from .fab.view.queries import FabView
    from .fab_view_contracts.generated import FabComponent, FabVariations

# A Pick and Place unit's nanometres.
_UNIT_NM = {"mm": 1_000_000, "mils": 25_400}
# BOM rules that group the parts by their library reference alone: each
# part's line's design number is its ``SOURCELIBREFERENCE``, and no rule
# reads a package, so the view builds no package table.
_LIBRARY_RULES = FabBomRules(
    key=("$DesignItemId",),
    design_number="$DesignItemId",
    part_number="",
    description=(),
    description_separator="",
    description_fallback="",
    characteristics=(),
    bom=True,
    populate=False,
)


def view_pnp_entries(
    pcbdoc: AltiumPcbDoc,
    *,
    project: Path | None,
    variant: str | None,
    units: str,
    exclude_no_bom: bool,
    position_mode: PnpPositionMode,
    schematic: Mapping[str, NetlistComponent] | None,
) -> list[PnpEntry]:
    """Every fitted part the board's view places for Pick and Place, a
    panel's copies' included, each at its pick-and-place centre (or its
    footprint origin) less the board origin, in ``units`` to four places;
    with ``exclude_no_bom`` the kinds a BOM leaves out are left out. With
    ``schematic`` (by designator), a part's comment, description, parameters
    and kind come from its schematic component where it has one."""

    from .altium_netlist_model import PnpEntry

    scale = _unit_nm(units)
    view = _assembly_view(pcbdoc, project, variant, "designator")
    origin = view.board().origin
    entries: list[PnpEntry] = []
    for component in view.placements():
        if not component.fitted:
            continue
        designator = _listed(component)
        sch = schematic.get(designator) if schematic is not None else None
        if exclude_no_bom and not _in_bom(component, sch, schematic is not None):
            continue
        x_nm, y_nm = _position_nm(component, position_mode)
        comment, description, parameters = _pnp_metadata(
            component, sch, schematic is not None
        )
        entries.append(
            PnpEntry(
                designator=designator,
                comment=comment,
                layer=component.side,
                footprint=component.footprint,
                center_x=round((x_nm - origin.x) / scale, 4),
                center_y=round((y_nm - origin.y) / scale, 4),
                rotation=component.rotation / 1000.0,
                description=description,
                parameters=parameters,
            )
        )
    return entries


def view_pcb_bom(
    pcbdoc: AltiumPcbDoc, *, project: Path | None, variant: str | None
) -> list[dict[str, object]]:
    """One row per part of the board's PcbDoc BOM, in record order: every
    part but the kinds a BOM leaves out and a panel's copies, each with its
    comment as its value, its footprint, its library reference (the
    record's ``SOURCELIBREFERENCE``, read through the view's BOM rules), its
    description and parameters under the variant (by UniqueId) and whether
    the variant leaves it out (``dnp``)."""

    from .fab.pick_place import NO_BOM_KINDS

    view = _assembly_view(pcbdoc, project, variant, "unique_id", library_rules=True)
    library = {
        item: line.design_number for line in view.bom() for item in line.components
    }
    rows: list[dict[str, object]] = []
    for component in view.placements():
        if component.copy is not UNSET or component.kind in NO_BOM_KINDS:
            continue
        rows.append(
            {
                "designator": _listed(component),
                "value": _text(component.comment),
                "footprint": component.footprint,
                "library_ref": library.get(component.id, ""),
                "description": _text(component.description),
                "sheet": "",
                "parameters": _parameters(component),
                "dnp": not component.fitted,
            }
        )
    return rows


def _assembly_view(
    pcbdoc: AltiumPcbDoc,
    project: Path | None,
    variant: str | None,
    variations: FabVariations,
    *,
    library_rules: bool = False,
) -> FabView:
    """The board's view as its Pick and Place or BOM reads it, in the
    design's project: saved, a panel's copies flattened, the variant
    applied. ``library_rules`` groups the BOM by library reference alone,
    which reads no package table."""

    from .fab.fab import ContextOptions

    context: ContextOptions = {}
    if project is not None:
        context["project"] = str(project)
    if variant:
        context["variant"] = variant
    return pcbdoc.fab(**context)._assembly_view(
        variations, bom_rules=_LIBRARY_RULES if library_rules else None
    )


def _unit_nm(units: str) -> int:
    scale = _UNIT_NM.get(units)
    if scale is None:
        raise ValueError(f"Unknown units: {units}. Use 'mm' or 'mils'.")
    return scale


def _listed(component: FabComponent) -> str:
    listed = component.output_designator
    return listed if isinstance(listed, str) else component.designator


def _text(value: str | object) -> str:
    return value if isinstance(value, str) else ""


def _parameters(component: FabComponent) -> dict[str, str]:
    """A part's parameters by name, the first row of a name that repeats
    winning, as the board's component record reads them."""

    found: dict[str, str] = {}
    for item in component.parameters:
        found.setdefault(item.name, item.value)
    return found


def _position_nm(
    component: FabComponent, position_mode: PnpPositionMode
) -> tuple[int, int]:
    """The part's pick-and-place centre, or its footprint's origin."""

    if position_mode == PNP_POSITION_MODE_COMPONENT_ORIGIN:
        return round(component.placement.tx), round(component.placement.ty)
    return int(component.center.x), int(component.center.y)


def _in_bom(
    component: FabComponent, sch: NetlistComponent | None, use_schematic: bool
) -> bool:
    """Whether a part is of a kind a BOM lists: its schematic component's
    kind where it has one, every part without one when the schematic
    supplies the metadata, else the board's kind."""

    from .altium_common_enums import ComponentKind
    from .altium_component_kind import component_kind_includes_in_bom
    from .fab.pick_place import NO_BOM_KINDS

    if sch is not None:
        return component_kind_includes_in_bom(ComponentKind(sch.component_kind))
    return use_schematic or component.kind not in NO_BOM_KINDS


def _pnp_metadata(
    component: FabComponent, sch: NetlistComponent | None, use_schematic: bool
) -> tuple[str, str, dict[str, str]]:
    """A part's comment, description and parameters: its schematic
    component's where it has one; else the board's, its parameters keeping
    the comment as ``Comment`` (with the schematic supplying the metadata,
    a part without a schematic component has no comment)."""

    if sch is not None:
        return (
            sch.value,
            sch.description,
            {str(name): str(value) for name, value in sch.parameters.items()},
        )
    parameters = _parameters(component)
    description = _text(component.description)
    if use_schematic:
        return "", description, parameters
    comment = _text(component.comment)
    kept = {
        name: value
        for name, value in parameters.items()
        if altium_name_key(name) != altium_name_key("Comment")
    }
    kept["Comment"] = comment
    return comment, description, kept
