"""One IPC-2581 step from a Fab view: the layers it declares, the features
it writes on each, its padstacks, packages and components, as the view
states them.

The layers are the view's copper (a plane written from its
``PLANE<n>COPPER`` key on the plane's own layer), dielectric, overlay, solder
mask and paste keys, every stack context's, a mask's or paste's numbered
films written on their ``base`` layer; then the document layers its
components' placement layers and its package pads name. A padstack is one
owner's lands (every land item of one ``source``), its hole and its
openings. A copy whose array transmits some layers only leaves the others
empty (``emptied``). Copies a ``StepRepeat`` cannot hold (``CopiedRepeats``)
are written in the step from the panel's flattened view: its items, holes
and components whose ``copy`` is one of theirs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
import re
from typing import TYPE_CHECKING

from msgspec import UnsetType

from altium_monkey.fab.view.queries import FabView
from altium_monkey.fab.virtual._params import VirtualDiagnosticCollector
from altium_monkey.fab.virtual._types import (
    VIRTUAL_LAYER_KEYS,
    VIRTUAL_LAYER_SPECS,
    canonical_virtual_layer_key,
)
from altium_monkey.fab_view_contracts.generated import (
    FabComponent,
    FabDiagnostic,
    FabHole,
    FabLand,
    FabLayer,
    FabPackage,
    FabProfile,
    FabSeverity,
    FabStackup,
)
from altium_monkey.geom.generated import GeomDisk2D

from .view_features import LayerItem

if TYPE_CHECKING:
    from altium_monkey.fab.virtual._types import VirtualLayerOptions

# The layer function and side of each written role.
_FUNCTIONS = {
    "conductor": "SIGNAL",
    "plane": "PLANE",
    "dielectric": "DIELCORE",
    "silkscreen": "LEGEND",
    "solder_mask": "SOLDERMASK",
    "paste": "PASTEMASK",
    "document": "DOCUMENT",
    "assembly": "ASSEMBLY",
}
_SIDES = {"top": "TOP", "bottom": "BOTTOM", "internal": "INTERNAL"}
_LEGENDS = frozenset({"TOPOVERLAY", "BOTTOMOVERLAY"})
# The order of a step's content: copper, then overlays, masks, paste, document, assembly.
CONTENT_ORDER = (
    "conductor",
    "plane",
    "silkscreen",
    "solder_mask",
    "paste",
    "document",
    "assembly",
)
_COPPER = frozenset({"conductor", "plane"})
_DOCUMENT_ROLES = frozenset({"keepout", "mechanical", "drill_drawing"})
_DOCUMENT_LAYER_KEY = re.compile(
    r"^(?:KEEPOUT|MECHANICAL[1-9]\d*|DRILLDRAWING[1-9]\d*)$"
)


def validate_document_layers(
    keys: tuple[str, ...] | None,
) -> frozenset[str] | None:
    """Validate an explicit ``document_layers`` selection; ``None`` means all
    non-empty document layers."""

    if keys is None:
        return None
    invalid = [key for key in keys if not _DOCUMENT_LAYER_KEY.fullmatch(key)]
    if invalid:
        raise ValueError(
            "document_layers accepts KEEPOUT, MECHANICAL<n>, or DRILLDRAWING<n> "
            f"keys; got {', '.join(repr(key) for key in invalid)}"
        )
    return frozenset(keys)


def validate_virtual_layers(keys: tuple[str, ...]) -> tuple[str, ...]:
    """Validate and normalize IPC-2581 virtual layer keys (including aliases), preserving order."""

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
        raise ValueError(
            f"virtual_layers accepts {known}; got "
            f"{', '.join(repr(item) for item in invalid)}"
        )
    return tuple(normalized)


@dataclass(frozen=True, slots=True)
class WrittenLayer:
    """A layer the step declares: its identifier's source (the real layer's
    key), what it is, and the view keys whose items it writes."""

    key: str
    role: str
    side: str
    keys: tuple[str, ...]

    @property
    def function(self) -> str:
        return _FUNCTIONS[self.role]


@dataclass(slots=True)
class PadStack:
    """One owner's lands, by the layer each is written on, and its hole."""

    source: str
    net: str | None
    lands: list[tuple[str, FabLand]] = field(default_factory=list)
    hole: FabHole | None = None


@dataclass(frozen=True, slots=True)
class CopiedRepeats:
    """Copies a step writes as its own content: the repeats' ids and the
    flattened view that states them."""

    ids: frozenset[str]
    view: FabView


# Reports a note: its code, severity, message, the view key and the source.
StepNote = Callable[[str, FabSeverity, str, str | None, str | None], None]


@dataclass(frozen=True)
class Step:
    """One written step: its view's answers, prepared."""

    key: str
    name: str
    view: FabView
    scope: str
    layers: tuple[WrittenLayer, ...]
    features: dict[str, tuple[LayerItem, ...]]
    padstacks: tuple[PadStack, ...]
    cavities: dict[str, tuple[tuple[int, PadStack], ...]]
    packages: tuple[tuple[str, FabPackage], ...]
    components: tuple[tuple[str, str, FabComponent], ...]
    profile: FabProfile | None
    stackup: FabStackup | None
    thru: frozenset[str]
    virtual_diagnostics: tuple[FabDiagnostic, ...] = ()

    def scoped(self, source: str) -> str:
        return f"{self.scope}{source}"

    def written(self, role: str) -> tuple[WrittenLayer, ...]:
        return tuple(layer for layer in self.layers if layer.role == role)


def written_layers(rows: tuple[FabLayer, ...]) -> list[WrittenLayer]:
    """The physical layers a step declares, in the matrix order: copper,
    planes (from their ``PLANE<n>COPPER`` key), dielectrics, the overlays,
    each mask and paste layer with its numbered films."""

    copper = {
        row.base: row.key
        for row in rows
        if row.role == "plane_copper" and isinstance(row.base, str)
    }
    found: dict[str, WrittenLayer] = {}
    for row in rows:
        layer = _written(row, copper)
        if layer is None:
            continue
        held = found.get(layer.key)
        found[layer.key] = (
            layer
            if held is None
            else WrittenLayer(held.key, held.role, held.side, held.keys + layer.keys)
        )
    return list(found.values())


def _written(row: FabLayer, copper: dict[str, str]) -> WrittenLayer | None:
    side = _SIDES.get(row.side, "NONE")
    if row.role == "conductor" and row.polarity == "negative":
        keys = (copper[row.key],) if row.key in copper else ()
        return WrittenLayer(row.key, "plane", "NONE", keys)
    if row.role == "conductor":
        return WrittenLayer(row.key, "conductor", side, (row.key,))
    if row.role == "dielectric":
        return WrittenLayer(row.key, "dielectric", "NONE", ())
    if row.role == "silkscreen" and row.key in _LEGENDS:
        return WrittenLayer(row.key, "silkscreen", side, (row.key,))
    if row.role in ("solder_mask", "paste"):
        base = row.base if isinstance(row.base, str) else row.key
        return WrittenLayer(base, row.role, side, (row.key,))
    return None


class _Builder:
    """A step's padstacks and features, gathered in the writer's order."""

    def __init__(self, view: FabView, emptied: frozenset[str], note: StepNote) -> None:
        self.view = view
        self.emptied = emptied
        self.note = note
        self.stacks: dict[str, PadStack] = {}
        self.features: dict[str, list[LayerItem]] = {}

    def stack(self, source: str, net: str | None, item: str) -> PadStack:
        found = self.stacks.get(source)
        if found is None:
            found = self.stacks[source] = PadStack(source, net)
        elif found.net != net:
            self.note(
                "ipc2581_padstack_net_unconfirmed",
                "warning",
                f"{item!r} names another net than its padstack; the padstack "
                "keeps the net of its first item.",
                None,
                source,
            )
        return found

    def add_layer(
        self, layer: WrittenLayer, extra: Callable[[str], Iterable[LayerItem]]
    ) -> None:
        """A layer's items: an owner's lands joined to its padstack (an
        overlay's too, as Altium writes a pad on an overlay), the rest its
        features."""

        features = self.features.setdefault(layer.key, [])
        for key in layer.keys:
            if key in self.emptied:
                continue
            items = self.view.layer(key)
            for item in (*_all(items.lands), *extra(key)):
                self.add_item(layer.key, item, features)
            features.extend(_all(items.strokes))
            features.extend(_all(items.areas))

    def add_item(
        self, layer_key: str, item: LayerItem, features: list[LayerItem]
    ) -> None:
        if isinstance(item, FabLand) and isinstance(item.source, str):
            net = item.net if isinstance(item.net, str) else None
            self.stack(item.source, net, item.source).lands.append((layer_key, item))
        else:
            features.append(item)

    def add_hole(self, hole: FabHole) -> None:
        source = hole.source if isinstance(hole.source, str) else hole.id
        net = hole.net if isinstance(hole.net, str) else None
        stack = self.stack(source, net, hole.id)
        if stack.hole is not None:
            self.note(
                "ipc2581_feature_not_written",
                "error",
                f"duplicate_source_hole: hole {hole.id!r}: its source already "
                "has a hole",
                None,
                source,
            )
            return
        stack.hole = hole


from altium_monkey.fab.view.virtual_keys import _listed as _all


def prepare_step(
    view: FabView,
    names: tuple[str, str, str],
    emptied: frozenset[str],
    copied: CopiedRepeats | None,
    note: StepNote,
    document_layers: frozenset[str] | None = None,
    virtual_layers: tuple[str, ...] = (),
    virtual_options: VirtualLayerOptions | None = None,
) -> Step:
    """A step of ``view`` (``names``: its registry key, its name and the
    scope its parts' sources take), its ``emptied`` keys left empty and the
    ``copied`` repeats' copies written in it."""

    layers = written_layers(view.layers())
    builder = _Builder(view, emptied, note)
    _add_layers(builder, layers, copied)
    pads = _package_pads(view, builder, emptied)
    packages, components = _parts(view, copied)
    document = _document_layers(
        view, builder, copied, layers, components, pads, document_layers
    )
    virtual, virtual_diagnostics = _virtual_layers(
        view, builder, virtual_layers, virtual_options
    )
    padstacks = tuple(builder.stacks.values())
    thru = frozenset(
        {stack.source for stack in padstacks if stack.hole}
        | {source for sources in pads.values() for source in sources}
    )
    return Step(
        key=names[0],
        name=names[1],
        view=view,
        scope=names[2],
        layers=(*layers, *document, *virtual),
        features={key: tuple(items) for key, items in builder.features.items()},
        padstacks=padstacks,
        cavities=_cavities(view, layers, padstacks),
        packages=packages,
        components=components,
        profile=view.profile(),
        stackup=view.stackup(),
        thru=thru,
        virtual_diagnostics=virtual_diagnostics,
    )


def _add_layers(
    builder: _Builder, layers: list[WrittenLayer], copied: CopiedRepeats | None
) -> None:
    """Every layer's items and the holes, in the order padstacks are made
    in: copper and overlays, the holes, then masks and paste."""

    extra = _copied_items(copied, builder.emptied)
    for layer in layers:
        if layer.role in ("conductor", "plane", "silkscreen"):
            builder.add_layer(layer, extra)
    for hole in (*builder.view.holes(), *_copied_holes(copied)):
        builder.add_hole(hole)
    for role in ("solder_mask", "paste"):
        for layer in layers:
            if layer.role == role:
                builder.add_layer(layer, extra)


def _copied_items(
    copied: CopiedRepeats | None, emptied: frozenset[str]
) -> Callable[[str], Iterable[LayerItem]]:
    """The copies' items of a key from the flattened view, lands first."""

    if copied is None:
        return lambda key: ()

    def items(key: str) -> Iterable[LayerItem]:
        answer = copied.view.layer(key)
        for group in (answer.lands, answer.strokes, answer.areas):
            for item in _all(group):
                if _copy(item) in copied.ids:
                    yield item

    return items


def _copy(item: LayerItem | FabHole | FabComponent) -> str | None:
    return item.copy if isinstance(item.copy, str) else None


def _copied_holes(copied: CopiedRepeats | None) -> tuple[FabHole, ...]:
    if copied is None:
        return ()
    return tuple(hole for hole in copied.view.holes() if _copy(hole) in copied.ids)


def _package_pads(
    view: FabView, builder: _Builder, emptied: frozenset[str]
) -> dict[str, list[str]]:
    """Each mechanical key's package pads (the lands of owners with no
    padstack, which the copper keys never draw), joined to their owners'
    padstacks; drawn only where ``owners()`` lists such an owner."""

    if all(isinstance(owner.padstack, str) for owner in view.owners()):
        return {}
    found: dict[str, list[str]] = {}
    for row in view.layers():
        if row.role != "mechanical" or row.key in emptied:
            continue
        for land in _all(view.layer(row.key).lands):
            if land.kind == "pad_land" and isinstance(land.source, str):
                builder.add_item(row.key, land, [])
                found.setdefault(row.key, []).append(land.source)
    return found


# A step's packages by key, and its components by key with their package's.
_Packages = list[tuple[str, FabPackage]]
_Components = list[tuple[str, str, FabComponent]]


def _parts(
    view: FabView, copied: CopiedRepeats | None
) -> tuple[
    tuple[tuple[str, FabPackage], ...], tuple[tuple[str, str, FabComponent], ...]
]:
    """The packages and components the step writes: the view's own, then
    the copied repeats', whose packages are keyed apart (``copied:``)."""

    packages: _Packages = [(package.id, package) for package in view.packages()]
    components: _Components = [
        (component.id, component.package, component)
        for component in view.components()
        if isinstance(component.package, str)
    ]
    if copied is not None:
        _add_copied_parts(copied, packages, components)
    return tuple(packages), tuple(components)


def _add_copied_parts(
    copied: CopiedRepeats, packages: _Packages, components: _Components
) -> None:
    flat = {package.id: package for package in copied.view.packages()}
    used: dict[str, FabPackage] = {}
    for component in copied.view.components():
        package = component.package
        if _copy(component) in copied.ids and isinstance(package, str):
            used.setdefault(package, flat[package])
            components.append((component.id, f"copied:{package}", component))
    packages.extend((f"copied:{key}", package) for key, package in used.items())


def _document_layers(
    view: FabView,
    builder: _Builder,
    copied: CopiedRepeats | None,
    layers: list[WrittenLayer],
    components: tuple[tuple[str, str, FabComponent], ...],
    pads: dict[str, list[str]],
    selected: frozenset[str] | None,
) -> tuple[WrittenLayer, ...]:
    """Non-empty document layers (``KEEPOUT``, ``MECHANICAL<n>``,
    ``DRILLDRAWING<n>``) admitted by ``selected``, plus any placement or
    package-pad layers the step does not write otherwise."""

    written = {key for layer in layers for key in (layer.key, *layer.keys)}
    extra = _copied_items(copied, builder.emptied)
    result: list[WrittenLayer] = []
    emitted: set[str] = set()
    for row in view.layers():
        if (
            row.role not in _DOCUMENT_ROLES
            or row.key in written
            or row.key in builder.emptied
        ):
            continue
        if selected is not None and row.key not in selected:
            continue
        items = view.layer(row.key)
        pad_sources = set(pads.get(row.key, ()))
        features: list[LayerItem] = [
            land
            for land in _all(items.lands)
            if not (
                land.kind == "pad_land"
                and isinstance(land.source, str)
                and land.source in pad_sources
            )
        ]
        features.extend(_all(items.strokes))
        features.extend(_all(items.areas))
        features.extend(extra(row.key))
        if not features:
            continue
        builder.features[row.key] = features
        result.append(WrittenLayer(row.key, "document", "INTERNAL", (row.key,)))
        emitted.add(row.key)

    required_keys = {
        component.placement_layer
        for _, _, component in components
        if isinstance(component.placement_layer, str)
    } | set(pads)
    for key in sorted(required_keys - written - emitted):
        result.append(
            WrittenLayer(key, "document", "INTERNAL", (key,) if key in pads else ())
        )
    return tuple(result)


def _virtual_layers(
    view: FabView,
    builder: _Builder,
    virtual_layers: tuple[str, ...],
    virtual_options: VirtualLayerOptions | None,
) -> tuple[tuple[WrittenLayer, ...], tuple[FabDiagnostic, ...]]:
    """Non-empty board-derived virtual layers written as IPC-2581 ``ASSEMBLY``
    or ``DOCUMENT`` layers outside ``<StackupGroup>``."""

    if not virtual_layers:
        return (), ()
    from altium_monkey.fab.virtual import build_virtual_layer

    result: list[WrittenLayer] = []
    collector = VirtualDiagnosticCollector()
    for raw_key in virtual_layers:
        key = canonical_virtual_layer_key(raw_key) or raw_key.strip().upper()
        rendered = build_virtual_layer(view, key, virtual_options)
        collector.extend(rendered.diagnostics)
        items = rendered.to_fab_layer_items()
        features: list[LayerItem] = [
            *_all(items.lands),
            *_all(items.strokes),
            *_all(items.areas),
        ]
        if not features:
            continue
        builder.features[key] = features
        spec = VIRTUAL_LAYER_SPECS[key]
        if key == "CUTOUTS":
            role, side = "document", "ALL"
        else:
            role = "assembly"
            side = (
                "TOP"
                if spec.side == "top"
                else ("BOTTOM" if spec.side == "bottom" else "ALL")
            )
        result.append(WrittenLayer(key, role, side, ()))
    return tuple(result), collector.to_tuple()


def _cavities(
    view: FabView, layers: list[WrittenLayer], padstacks: tuple[PadStack, ...]
) -> dict[str, tuple[tuple[int, PadStack], ...]]:
    """Each copper layer's slot cavities: every hole that is no disk, on
    each copper layer of its drill pair's span, with its padstack's
    ordinal."""

    copper = [layer.key for layer in layers if layer.role in _COPPER]
    spans = {pair.id: pair.span_keys for pair in view.drill_pairs()}
    found: dict[str, list[tuple[int, PadStack]]] = {}
    for ordinal, stack in enumerate(padstacks, start=1):
        hole = stack.hole
        if hole is None or isinstance(hole.shape, GeomDisk2D):
            continue
        for key in _span(copper, spans.get(hole.drill_pair)):
            found.setdefault(key, []).append((ordinal, stack))
    return {key: tuple(items) for key, items in found.items()}


def _span(copper: list[str], ends: tuple[str, str] | None) -> list[str]:
    if ends is None or ends[0] not in copper or ends[1] not in copper:
        return []
    first, last = sorted((copper.index(ends[0]), copper.index(ends[1])))
    return copper[first : last + 1]


__all__ = [
    "CONTENT_ORDER",
    "CopiedRepeats",
    "PadStack",
    "Step",
    "StepNote",
    "WrittenLayer",
    "prepare_step",
    "validate_document_layers",
    "validate_virtual_layers",
    "written_layers",
]
