"""Component inventory helpers for generated PCB SVG configs.

Uses ``FabView`` + ``altium_monkey.fab.virtual.resolve_diode_component`` +
``choose_pin1_pad_designator`` so ``pcb-svg --init-config`` shares the single
virtual-layer detection rule with Gerber, IPC-2581, and SVG rendering.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import TYPE_CHECKING, Literal

from msgspec import UNSET

from altium_monkey.fab.virtual import (
    VirtualLayerOptions,
    choose_pin1_pad_designator,
    resolve_diode_component,
)
from altium_monkey.fab_view_contracts.generated import (
    FabComponent,
    FabComponentPin,
    FabParameter,
)
from altium_monkey.geom.generated import Coordinate2D, GeomAffine2D

from altium_cruncher.altium_cruncher_pcb_workflow import (
    iter_pcb_render_inputs,
    load_design_for_pcb_input,
)

if TYPE_CHECKING:
    from altium_monkey.altium_pcbdoc import AltiumPcbDoc


_DESIGNATOR_SORT_RE = re.compile(r"^([A-Za-z]+)(\d+)(.*)$")


@dataclass(frozen=True, slots=True)
class PcbSvgComponentInventoryEntry:
    """One component entry used to annotate generated PCB SVG configs."""

    designator: str
    side: str
    footprint: str
    description: str
    pad_designators: tuple[str, ...]
    rotation_degrees: float
    unique_id: str
    diode_candidate: bool
    diode_reason: str
    cathode_pad: str | None
    pin1_pad: str | None

    @property
    def is_two_pin_diode(self) -> bool:
        return self.diode_candidate and len(self.pad_designators) == 2


@dataclass(frozen=True, slots=True)
class PcbSvgComponentInventory:
    """Board component inventory used by PCB SVG config generation."""

    board_key: str
    pcb_path: Path
    components: tuple[PcbSvgComponentInventoryEntry, ...]

    @property
    def diode_candidates(self) -> tuple[PcbSvgComponentInventoryEntry, ...]:
        return tuple(entry for entry in self.components if entry.diode_candidate)


def _designator_sort_key(value: str) -> tuple[str, int, str]:
    match = _DESIGNATOR_SORT_RE.match(value.strip())
    if not match:
        return (value.upper(), -1, "")
    prefix, number, suffix = match.groups()
    return (prefix.upper(), int(number), suffix.upper())


def _component_side(component: object) -> str:
    normalized = getattr(component, "get_layer_normalized", None)
    if callable(normalized):
        side = str(normalized()).strip().lower()
        if side:
            return side
    raw_layer = str(getattr(component, "layer", "") or "").strip().lower()
    if "bottom" in raw_layer:
        return "bottom"
    if "top" in raw_layer:
        return "top"
    return raw_layer or "unknown"


def _component_rotation(component: object) -> float:
    rotation = getattr(component, "get_rotation_degrees", None)
    if callable(rotation):
        try:
            value = rotation()
            if isinstance(value, (int, float, str)):
                return float(value)
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def _pads_for_component(pcbdoc: object, component_index: int) -> list[object]:
    pads = getattr(pcbdoc, "pads", []) or []
    return [
        pad
        for pad in pads
        if getattr(pad, "component_index", None) == component_index
    ]


def _pad_designators(pads: list[object]) -> tuple[str, ...]:
    values = {
        str(getattr(pad, "designator", "") or "").strip()
        for pad in pads
        if str(getattr(pad, "designator", "") or "").strip()
    }
    return tuple(sorted(values, key=_designator_sort_key))


def _pin1_param_from_fab(comp: FabComponent) -> str | None:
    params = comp.parameters
    if isinstance(params, type(UNSET)) or not params:
        return None
    for param in params:
        if param.name and param.name.strip().casefold() == "pin1_pad":
            val = param.value.strip()
            if val:
                return val
    return None


def _duck_component_params(component: object, desc: str) -> tuple[FabParameter, ...]:
    fab_params: list[FabParameter] = []
    raw_params = getattr(component, "parameters", None)
    if isinstance(raw_params, dict):
        fab_params.extend(
            FabParameter(name=str(k), value=str(v))
            for k, v in raw_params.items()
            if str(k).strip() and v is not None
        )
    raw_record = getattr(component, "raw_record", None)
    if isinstance(raw_record, dict):
        for key in ("SOURCEDESCRIPTION", "SOURCELIBREFERENCE", "COMMENT", "PATTERN"):
            val = raw_record.get(key)
            if val:
                fab_params.append(FabParameter(name=key, value=str(val)))
    if desc:
        fab_params.append(FabParameter(name="Description", value=desc))
    return tuple(fab_params)


def _fab_component_from_duck(
    component: object,
    index: int,
    pads: tuple[str, ...],
) -> FabComponent:
    """Adapt a lightweight mock component into a ``FabComponent`` so even
    unit-test mocks exercise the single ``FabView`` diode/pin1 resolver."""
    designator = str(getattr(component, "designator", "") or "").strip()
    side: Literal["top", "bottom"] = "bottom" if _component_side(component) == "bottom" else "top"
    desc = str(getattr(component, "description", "") or "")
    footprint = str(getattr(component, "footprint", "") or "")
    return FabComponent(
        id=f"component.{index}",
        designator=designator,
        side=side,
        kind="standard",
        placement=GeomAffine2D(a=1.0, b=0.0, c=0.0, d=1.0, tx=0.0, ty=0.0),
        footprint=footprint,
        description=desc or UNSET,
        fitted=True,
        unique_id=str(getattr(component, "unique_id", "") or "") or UNSET,
        pins=tuple(
            FabComponentPin(name=p, package_pin=pin_idx)
            for pin_idx, p in enumerate(pads)
        ),
        rotation=0,
        center=Coordinate2D(x=0, y=0),
        height=0,
        standoff=0,
        saved_height=0,
        variants=(),
        mount="smd",
        parameters=_duck_component_params(component, desc),
    )


def _entry_from_fab_component(
    fab_comp: FabComponent,
    *,
    side: str,
    footprint: str,
    description: str,
    rotation_degrees: float,
    unique_id: str,
    options: VirtualLayerOptions,
) -> PcbSvgComponentInventoryEntry:
    designator = fab_comp.designator.strip()
    pins = () if isinstance(fab_comp.pins, type(UNSET)) else (fab_comp.pins or ())
    pads = tuple(
        sorted(
            {pin.name.strip() for pin in pins if pin.name.strip()},
            key=_designator_sort_key,
        )
    )
    resolved = resolve_diode_component(fab_comp, options)
    diode_candidate = resolved is not None
    diode_reason = f"fab-virtual:{resolved.diode_type}" if resolved is not None else ""
    cathode_pad: str | None = None
    if resolved is not None and resolved.cathode_pins:
        cathode_pad = resolved.cathode_pins[0].name.strip() or None
    pin1_param = _pin1_param_from_fab(fab_comp)
    pin1_pad = choose_pin1_pad_designator(
        pads,
        component_designator=designator,
        pad_parameter_value=pin1_param,
    )
    return PcbSvgComponentInventoryEntry(
        designator=designator,
        side=side,
        footprint=footprint,
        description=description,
        pad_designators=pads,
        rotation_degrees=rotation_degrees,
        unique_id=unique_id,
        diode_candidate=diode_candidate,
        diode_reason=diode_reason,
        cathode_pad=cathode_pad,
        pin1_pad=pin1_pad,
    )


def _inventory_entries_from_fab(
    pcbdoc: "AltiumPcbDoc",
    source_components: list[object],
    options: VirtualLayerOptions,
) -> list[PcbSvgComponentInventoryEntry]:
    view = pcbdoc.fab().view()
    source_by_index = {f"component.{i}": c for i, c in enumerate(source_components)}
    entries: list[PcbSvgComponentInventoryEntry] = []
    for fab_comp in view.placements():
        if not fab_comp.designator.strip():
            continue
        src = source_by_index.get(fab_comp.id)
        footprint = (
            fab_comp.footprint
            if isinstance(fab_comp.footprint, str)
            else str(getattr(src, "footprint", "") or "")
        )
        unique_id = (
            fab_comp.unique_id
            if isinstance(fab_comp.unique_id, str)
            else str(getattr(src, "unique_id", "") or "")
        )
        entries.append(
            _entry_from_fab_component(
                fab_comp,
                side=str(fab_comp.side),
                footprint=footprint,
                description=str(getattr(src, "description", "") or ""),
                rotation_degrees=_component_rotation(src) if src is not None else 0.0,
                unique_id=unique_id,
                options=options,
            )
        )
    return entries


def _inventory_entries_from_duck(
    pcbdoc: object,
    source_components: list[object],
    options: VirtualLayerOptions,
) -> list[PcbSvgComponentInventoryEntry]:
    entries: list[PcbSvgComponentInventoryEntry] = []
    for index, component in enumerate(source_components):
        if not str(getattr(component, "designator", "") or "").strip():
            continue
        pads = _pad_designators(_pads_for_component(pcbdoc, index))
        entries.append(
            _entry_from_fab_component(
                _fab_component_from_duck(component, index, pads),
                side=_component_side(component),
                footprint=str(getattr(component, "footprint", "") or ""),
                description=str(getattr(component, "description", "") or ""),
                rotation_degrees=_component_rotation(component),
                unique_id=str(getattr(component, "unique_id", "") or ""),
                options=options,
            )
        )
    return entries


def build_pcb_svg_component_inventory_from_pcbdoc(
    *,
    board_key: str,
    pcb_path: Path,
    pcbdoc: "AltiumPcbDoc",
) -> PcbSvgComponentInventory:
    """Build a component inventory via ``FabView`` virtual-layer resolvers without HLR work."""
    options = VirtualLayerOptions()
    source_components = list(getattr(pcbdoc, "components", []) or [])
    if hasattr(pcbdoc, "fab") and callable(pcbdoc.fab):
        entries = _inventory_entries_from_fab(pcbdoc, source_components, options)
    else:
        entries = _inventory_entries_from_duck(pcbdoc, source_components, options)
    return PcbSvgComponentInventory(
        board_key=board_key,
        pcb_path=Path(pcb_path),
        components=tuple(
            sorted(entries, key=lambda item: _designator_sort_key(item.designator))
        ),
    )


def load_pcb_svg_component_inventory(
    input_file: Path,
    *,
    pcbdoc_selector: Path | str | None = None,
) -> tuple[PcbSvgComponentInventory, ...]:
    """Load component inventories for a PcbDoc/PrjPcb without invoking Geometer."""
    design, _source_tag = load_design_for_pcb_input(input_file)
    render_inputs = iter_pcb_render_inputs(design, pcbdoc_selector=pcbdoc_selector)
    return tuple(
        build_pcb_svg_component_inventory_from_pcbdoc(
            board_key=render_input.board_key,
            pcb_path=render_input.pcb_path,
            pcbdoc=render_input.pcbdoc,
        )
        for render_input in render_inputs
    )


__all__ = [
    "PcbSvgComponentInventory",
    "PcbSvgComponentInventoryEntry",
    "build_pcb_svg_component_inventory_from_pcbdoc",
    "load_pcb_svg_component_inventory",
]
