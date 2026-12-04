"""Altium-specific FabView adapter helpers isolated from neutral ODB++ lowering."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from msgspec import UnsetType

from altium_monkey.fab.view.queries import FabView
from altium_monkey.fab.virtual._types import (
    VIRTUAL_LAYER_KEYS,
    canonical_virtual_layer_key,
)
from altium_monkey.fab_view_contracts.generated import (
    FabComponent,
    FabDiagnostic,
    FabDrillPair,
    FabHole,
    FabLayerItems,
)

from .units import ALTIUM_COPPER_OZ_BASIS_TENTH_NM

if TYPE_CHECKING:
    from altium_monkey.fab.virtual._types import VirtualLayerOptions

DEFAULT_SOURCE_SOFTWARE = "AltiumMonkey"
DEFAULT_COPPER_OZ_BASIS_TENTH_NM = ALTIUM_COPPER_OZ_BASIS_TENTH_NM


@dataclass(frozen=True, slots=True)
class BackdrillSpec:
    """Resolved neutral backdrill direction and per-hole max stub lengths (nm)."""

    direction: str
    hole_stubs: tuple[int | None, ...]
    max_stub_nm: int | None


@dataclass(frozen=True, slots=True)
class ExtraDocumentLayer:
    """Pre-rendered document layer injected by the host adapter (e.g. virtual layers)."""

    key: str
    items: FabLayerItems


def resolve_component_height_nm(comp: FabComponent) -> int:
    """Resolve component height in nm, honoring Altium's ``saved_height`` override."""

    raw_h = comp.saved_height if comp.saved_height != 0 else comp.height
    return max(0, raw_h)


def is_nomenclature_source(source: str | UnsetType | None) -> bool:
    """Return True when an Altium FabView item source identifies text nomenclature."""

    return isinstance(source, str) and source.startswith("text.")


def _index_backdrill_stubs(view: FabView) -> dict[tuple[str, str], int]:
    stubs: dict[tuple[str, str], int] = {}
    for hole in view.holes():
        if isinstance(hole.backdrills, UnsetType):
            continue
        for bd in hole.backdrills:
            if bd.max_stub <= 0:
                continue
            stubs[(hole.id, bd.face)] = bd.max_stub
            if isinstance(hole.source, str):
                stubs[(hole.source, bd.face)] = bd.max_stub
    return stubs


def _backdrill_direction(
    pair: FabDrillPair,
    holes: Sequence[FabHole],
    copper_order: Mapping[str, int],
) -> str:
    if pair.direction == "top_to_bottom":
        return "top2bottom"
    if pair.direction == "bottom_to_top":
        return "bottom2top"
    for hole in holes:
        if hole.id.endswith(".backdrill.bottom"):
            return "bottom2top"
        if hole.id.endswith(".backdrill.top"):
            return "top2bottom"
    s_idx = copper_order.get(pair.span_keys[0], 0)
    e_idx = copper_order.get(pair.span_keys[1], 0)
    last_idx = max(copper_order.values(), default=0)
    if s_idx > e_idx or (e_idx == last_idx and s_idx > 0):
        return "bottom2top"
    return "top2bottom"


def _lookup_hole_stub(
    hole: FabHole, face: str, stub_index: Mapping[tuple[str, str], int]
) -> int | None:
    if not isinstance(hole.backdrills, UnsetType):
        for bd in hole.backdrills:
            if bd.face == face and bd.max_stub > 0:
                return bd.max_stub
    base_id = hole.id.removesuffix(f".backdrill.{face}")
    if (base_id, face) in stub_index:
        return stub_index[(base_id, face)]
    if isinstance(hole.source, str) and (hole.source, face) in stub_index:
        return stub_index[(hole.source, face)]
    return None


def index_backdrill_stubs(view: FabView) -> dict[tuple[str, str], int]:
    """Build the Altium host lookup table of ``(hole_key, face) -> max_stub_nm``."""

    return _index_backdrill_stubs(view)


def resolve_backdrill_spec(
    pair: FabDrillPair,
    holes: Sequence[FabHole],
    copper_order: Mapping[str, int],
    stub_index: Mapping[tuple[str, str], int],
) -> BackdrillSpec:
    """Resolve neutral ``BackdrillSpec`` from Altium drill pair + hole conventions."""

    direction = _backdrill_direction(pair, holes, copper_order)
    face = "top" if direction == "top2bottom" else "bottom"
    hole_stubs = tuple(_lookup_hole_stub(h, face, stub_index) for h in holes)
    positive_stubs = [val for val in hole_stubs if val is not None and val > 0]
    max_stub_nm = max(positive_stubs) if positive_stubs else None
    return BackdrillSpec(
        direction=direction,
        hole_stubs=hole_stubs,
        max_stub_nm=max_stub_nm,
    )


def validate_virtual_layers(
    keys: tuple[str, ...] | UnsetType | None,
) -> tuple[str, ...]:
    """Validate and normalize Altium virtual layer keys (including aliases)."""

    if keys is None or isinstance(keys, UnsetType) or not keys:
        return ()
    normalized: list[str] = []
    seen: set[str] = set()
    invalid: list[str] = []
    for raw in keys:
        canonical = canonical_virtual_layer_key(raw)
        if canonical is None:
            invalid.append(raw)
            continue
        if canonical not in seen:
            seen.add(canonical)
            normalized.append(canonical)
    if invalid:
        known = ", ".join(sorted(VIRTUAL_LAYER_KEYS))
        listed = ", ".join(repr(item) for item in invalid)
        raise ValueError(f"virtual_layers accepts {known}; got {listed}")
    return tuple(normalized)


def render_virtual_document_layers(
    view: FabView,
    virtual_layers: tuple[str, ...],
    virtual_options: VirtualLayerOptions | None,
) -> tuple[tuple[ExtraDocumentLayer, ...], tuple[FabDiagnostic, ...]]:
    """Render Altium virtual layers into neutral ``ExtraDocumentLayer`` payloads."""

    if not virtual_layers:
        return (), ()
    from altium_monkey.fab.virtual import (
        VirtualDiagnosticCollector,
        build_virtual_layer,
    )

    extras: list[ExtraDocumentLayer] = []
    collector = VirtualDiagnosticCollector()
    for key in virtual_layers:
        rendered = build_virtual_layer(view, key, virtual_options)
        collector.extend(rendered.diagnostics)
        extras.append(ExtraDocumentLayer(key=key, items=rendered.to_fab_layer_items()))
    return tuple(extras), collector.to_tuple()


def merge_virtual_diagnostics(
    groups: Sequence[tuple[FabDiagnostic, ...]],
) -> tuple[FabDiagnostic, ...]:
    """Deduplicate and merge virtual-layer diagnostics across panel steps."""

    if not any(groups):
        return ()
    from altium_monkey.fab.virtual import VirtualDiagnosticCollector

    collector = VirtualDiagnosticCollector()
    for group in groups:
        collector.extend(group)
    return collector.to_tuple()


__all__ = [
    "BackdrillSpec",
    "DEFAULT_COPPER_OZ_BASIS_TENTH_NM",
    "DEFAULT_SOURCE_SOFTWARE",
    "ExtraDocumentLayer",
    "index_backdrill_stubs",
    "is_nomenclature_source",
    "merge_virtual_diagnostics",
    "render_virtual_document_layers",
    "resolve_backdrill_spec",
    "resolve_component_height_nm",
    "validate_virtual_layers",
]
