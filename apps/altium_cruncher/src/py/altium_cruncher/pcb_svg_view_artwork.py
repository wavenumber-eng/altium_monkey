"""pcb-svg's physical layer artwork from the board's Fab view (plan
fab-view-unified, step svg V2b): each layer key's items in their style
categories, drawn by the Fab SVG writer, every source's run carrying the
editor attributes of pcb-svg's wire contract, derived from the view alone
(option D).

A run's ``data-object-ref`` is a hash over the view's revision (the board
file's SHA-256 and the view's context less its producer and the run's
moment, ``output_strings``), the layer key, and the run's first item's kind,
record and copy, written as a UUID. Its ``id``/``data-element-key`` is the
record's primitive id (``pcb-<kind>-<index>-L<layer>-main``), or for a
copy's item ``<copy>/<kind>.<record>``. Net and component attributes come
from ``nets()`` (a net's index is its place there, the records' order) and
``placements()``; layer attributes and paint from the output's frame. The
view states no polygon name, so ``data-polygon-name`` is not written.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import msgspec

from altium_monkey.altium_pcb_layer_ref import PcbLayerFamily, PcbLayerRef
from altium_monkey.fab.svg import (
    SvgWriterOptions,
    svg_hole_elements,
    svg_profile_paths,
    svg_view_item_elements,
)
from altium_monkey.fab.virtual import interior_cutouts

from .pcb_svg_cutout_scope import cutout_scope
from .pcb_svg_helpers import fab_page, style_color, style_enabled

if TYPE_CHECKING:
    from .pcb_svg_frame import SvgFrame
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import (
        FabArea,
        FabClear,
        FabComponent,
        FabHole,
        FabLand,
        FabNet,
        FabStroke,
    )

    ViewItem = FabLand | FabArea | FabStroke | FabClear

_REF_NAMESPACE = "altium_cruncher.pcb_svg.view_object.a0"
_COPPER_STYLES = (
    "copper_traces",
    "vias",
    "copper_polygons",
    "smd_pads",
    "through_hole_pads",
)
_LEGEND_STYLES = (
    "silkscreen_component_graphics",
    "silkscreen_board_graphics",
    "silkscreen_designators",
)
# The draw order of a layer's sources: Altium's record kinds, then any other
# in the view's order (the renderer's ``_fab_selected_source_order``).
_RANKS = {
    "region": 0,
    "shapebased-region": 0,
    "fill": 1,
    "pad": 2,
    "via": 3,
    "track": 4,
    "arc": 5,
    "text": 6,
}
_OBJECT_TYPES = {
    "arc": "altium.pcb.arc",
    "fill": "altium.pcb.fill",
    "pad": "altium.pcb.pad",
    "polygon": "altium.pcb.polygon",
    "region": "altium.pcb.region",
    "shapebased-region": "altium.pcb.shape_based_region",
    "text": "altium.pcb.text",
    "track": "altium.pcb.track",
    "via": "altium.pcb.via",
}
_RECORD = re.compile(r"([a-z_]+)\.(\d+)")
# The land roles of a through-layer pad or via (the Multi-Layer film's).
_THROUGH_ROLES = frozenset({"plated_pad", "non_plated_pad", "via"})


@dataclass(frozen=True)
class ViewArtwork:
    """What pcb-svg's layers read from one board's Fab view, gathered once."""

    query: FabView
    revision: str
    keys: frozenset[str]
    net_index: Mapping[str, int]
    # Each net's attributes past its index, by name: its UniqueId and its
    # classes joined (sorted by name, as pcb-svg lists them).
    net_values: Mapping[str, Mapping[str, str]]
    # Each component's attributes past its index, by id: its designator and
    # its UniqueId, from ``placements()`` (records alone).
    component_values: Mapping[str, Mapping[str, str]]
    # Each component pad's component and pin name, by the pad's record, from
    # ``placements()`` (a pad with no land too).
    pin_owners: Mapping[str, tuple[str, str]]
    copper_index: Mapping[str, int]
    spans: Mapping[int, tuple[str, str]]
    # Each copper key's hole mask elements, by the page they are drawn on.
    masks: dict[tuple[str, tuple[float, float], int], list[str]] = field(
        default_factory=dict
    )
    # Each record's first land on the signal layers, by record and copy.
    lands: dict[tuple[str, str], FabLand] = field(default_factory=dict)
    # Whether ``lands`` is gathered (a board may have none).
    lands_read: list[bool] = field(default_factory=list)
    # What other parts of pcb-svg gather once per board, by name (the holes'
    # paths by page and their display rules).
    cache: dict[object, object] = field(default_factory=dict)

    def land(self, source: object, copy: object) -> FabLand | None:
        """The record's first land on the signal layers (a pad's or via's),
        gathered once."""

        if not self.lands_read:
            self.lands.update(_signal_lands(self.query))
            self.lands_read.append(True)
        return self.lands.get((_text(source), _text(copy)))

    def pin(self, item: ViewItem) -> str | None:
        """A pad item's designator: its land's ``pin``, or for a piece of
        the pad that states none (a plane's), the pin its lands on the copper
        layers state."""

        pin = getattr(item, "pin", None)
        if isinstance(pin, str):
            return pin or None
        land = self.land(item.source, item.copy)
        found = land.pin if land is not None else None
        return found if isinstance(found, str) and found else None

    @staticmethod
    def of(query: FabView) -> ViewArtwork:
        rows = query.layers()
        nets = query.nets()
        placed = query.placements()
        return ViewArtwork(
            query=query,
            revision=_revision(query),
            keys=frozenset(row.key for row in rows),
            net_index={net.name: index for index, net in enumerate(nets)},
            net_values={net.name: _net_values(net) for net in nets},
            component_values={
                component.id: _component_values(component) for component in placed
            },
            pin_owners=_pin_owners(placed),
            copper_index={
                row.key: int(row.copper_index)
                for row in rows
                if isinstance(row.copper_index, int)
            },
            spans={
                pair.id: (pair.span_keys[0], pair.span_keys[1])
                for pair in query.drill_pairs()
            },
        )


def _revision(query: FabView) -> str:
    """The view's revision: the board file's SHA-256 and the view's context,
    less its producer's version and the run's moment and its strings."""

    context = msgspec.to_builtins(query.context())
    if isinstance(context, dict):
        context.pop("producer", None)
        context.pop("output_strings", None)
    seed = "\0".join((query.board().file.sha256, json.dumps(context, sort_keys=True)))
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _pin_owners(placed: Sequence[FabComponent]) -> dict[str, tuple[str, str]]:
    """Each component pad's component and pin name, by the pad's record."""

    return {
        pin.owner: (component.id, pin.name)
        for component in placed
        for pin in component.pins
        if isinstance(pin.owner, str)
    }


def _signal_lands(query: FabView) -> dict[tuple[str, str], FabLand]:
    """Each record's first land on the signal layers, by record and copy."""

    found: dict[tuple[str, str], FabLand] = {}
    for row in query.layers():
        if row.role != "conductor" or row.polarity != "positive":
            continue
        for land in query.layer(row.key).lands or ():
            if isinstance(land.source, str):
                found.setdefault((land.source, _text(land.copy)), land)
    return found


def view_object_ref(revision: str, layer_key: str, item: ViewItem) -> str:
    """A run's object ref: a hash over the view's revision, the layer key and
    the item's kind, record and copy, written as a UUID (version 7 form)."""

    return object_ref(
        revision, layer_key, _kind(item), _text(item.source), _text(item.copy)
    )


def object_ref(revision: str, *parts: str) -> str:
    """An object ref: a hash over the view's revision and the parts that name
    the object (a layer item's layer key, kind, record and copy; the
    profile's ``profile`` and ``outer``, or ``cutout`` and its record),
    written as a UUID (version 7 form)."""

    seed = "\x1f".join((_REF_NAMESPACE, revision, *parts))
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    variant = f"{(int(digest[15], 16) & 0x3) | 0x8:x}"
    return (
        f"{digest[:8]}-{digest[8:12]}-7{digest[12:15]}-"
        f"{variant}{digest[16:19]}-{digest[19:31]}"
    )


@dataclass(frozen=True)
class ArtworkRequest:
    """One physical token's artwork, as ``physical_artwork_results`` asks it."""

    ref: PcbLayerRef
    styles: dict[str, dict[str, object]]
    namespace: str
    record_filtered_empty: bool
    clip: bool
    clip_holes: bool
    keepout: bool


def physical_view_fragments(
    art: ViewArtwork, ctx: SvgFrame, request: ArtworkRequest
) -> list[str]:
    """The token's artwork fragments from the view, one per enabled style
    category (copper's five, the overlay's three, else one), the
    Multi-Layer film one; where the view has no key for the token, the
    empty fragment a view records (``_filtered``)."""

    if request.ref.token == "MULTILAYER":
        return [_multilayer_fragment(art, ctx, request)]
    keys = _token_keys(art, request.ref)
    if keys is None:
        return _filtered(art, ctx, request, copper=False, clip=False)
    return _layer_fragments(art, ctx, request, keys)


def _layer_fragments(
    art: ViewArtwork,
    ctx: SvgFrame,
    request: ArtworkRequest,
    keys: Sequence[str],
) -> list[str]:
    """The fragments of the view's keys a token draws."""

    layer = _layer_of(request.ref)
    if layer.keepout and not request.keepout:
        return _filtered(art, ctx, request, copper=False, clip=request.clip)
    items = [(key, item) for key in keys for item in _layer_items(art.query, key)]
    fragments = [
        _category_fragment(art, ctx, request, layer, category, items)
        for category in layer.categories
        if not category or style_enabled(request.styles, category)
    ]
    if fragments:
        return fragments
    return _filtered(art, ctx, request, copper=layer.masked, clip=False)


@dataclass(frozen=True)
class _Layer:
    """What a token's artwork is: its style categories (copper's five, the
    overlay's three, else one), whether it is copper, the Keep-Out layer, and
    whether the holes through it mask it (not a plane: its copper states its
    clearances, and no hole names a plane's layer)."""

    copper: bool
    masked: bool
    keepout: bool
    categories: tuple[str, ...]


def _layer_of(ref: PcbLayerRef) -> _Layer:
    copper = ref.family in {PcbLayerFamily.SIGNAL, PcbLayerFamily.INTERNAL_PLANE}
    legend = ref.token in {"TOPOVERLAY", "BOTTOMOVERLAY"}
    categories = _COPPER_STYLES if copper else _LEGEND_STYLES if legend else ("",)
    return _Layer(
        copper=copper,
        masked=copper and ref.family != PcbLayerFamily.INTERNAL_PLANE,
        keepout=ref.token == "KEEPOUT",
        categories=categories,
    )


def _filtered(
    art: ViewArtwork,
    ctx: SvgFrame,
    request: ArtworkRequest,
    *,
    copper: bool,
    clip: bool,
) -> list[str]:
    """The empty ``.filtered`` fragment a view records where its styles draw
    nothing of the token; none unless the request records it."""

    if not request.record_filtered_empty:
        return []
    namespace = request.namespace + ".filtered"
    return [_fragment(namespace, "", art, ctx, request, copper=copper, clip=clip)]


def _category_fragment(
    art: ViewArtwork,
    ctx: SvgFrame,
    request: ArtworkRequest,
    layer: _Layer,
    category: str,
    items: Sequence[tuple[str, ViewItem]],
) -> str:
    """One style category's fragment: its items' runs in its paint."""

    ref = request.ref
    paint = "keepout" if layer.keepout else category
    color = style_color(request.styles, paint, ctx.layer_ref_color(ref))
    chosen = [
        (key, item)
        for key, item in items
        if not category or _category(item, layer.copper) == category
    ]
    namespace = request.namespace + ("." + category if category else "")
    content = _runs(art, ctx, ref, chosen, namespace, color)
    return _fragment(
        namespace, content, art, ctx, request, copper=layer.masked, clip=request.clip
    )


def _multilayer_fragment(
    art: ViewArtwork, ctx: SvgFrame, request: ArtworkRequest
) -> str:
    """The Multi-Layer film, presentation only: each through-layer pad's or
    via's items once, from the first signal layer in stack order that has
    any, each named and attributed as on that layer, painted the film's
    colour (the renderer's ``_multilayer_product``)."""

    items = _first_layer_items(art, _through_sources(art))
    color = style_color(request.styles, "", ctx.layer_ref_color(request.ref))
    content = _runs(
        art, ctx, request.ref, items, request.namespace, color, own_layers=True
    )
    return _fragment(
        request.namespace, content, art, ctx, request, copper=False, clip=request.clip
    )


def _through_sources(art: ViewArtwork) -> set[tuple[str, str]]:
    """The board's own through-layer pads and vias, by their lands' roles,
    as the renderer's film (a copy's records are not the board's)."""

    art.land("", "")
    return {
        source
        for source, land in art.lands.items()
        if land.role in _THROUGH_ROLES and not source[1]
    }


def _first_layer_items(
    art: ViewArtwork, through: set[tuple[str, str]]
) -> list[tuple[str, ViewItem]]:
    """Each through-layer record's items on the first signal key, in stack
    order, that has any."""

    seen: set[tuple[str, str]] = set()
    items: list[tuple[str, ViewItem]] = []
    for row in art.query.layers():
        if row.role != "conductor" or row.polarity != "positive":
            continue
        found = [
            (row.key, item)
            for item in _layer_items(art.query, row.key)
            if _named(item) in through and _named(item) not in seen
        ]
        seen.update(_named(item) for _, item in found)
        items.extend(found)
    return items


def _named(item: ViewItem) -> tuple[str, str]:
    return (_text(item.source), _text(item.copy))


def _token_keys(art: ViewArtwork, ref: PcbLayerRef) -> list[str] | None:
    """The view's keys a token draws: a plane's positive copper
    (``PLANE<n>COPPER``); else its own and, for a mask or paste film, each
    numbered film of it; None where the view has no key for it."""

    token = ref.token
    if ref.family == PcbLayerFamily.INTERNAL_PLANE:
        copper = token + "COPPER"
        return [copper] if copper in art.keys else None
    if token not in art.keys:
        return None
    films = [
        row.key
        for row in art.query.layers()
        if row.key != token
        and row.base == token
        and row.role in ("solder_mask", "paste")
    ]
    return [token, *films]


def _layer_items(query: FabView, key: str) -> list[ViewItem]:
    answer = query.layer(key)
    return [
        *(answer.lands or ()),
        *(answer.areas or ()),
        *(answer.strokes or ()),
        *(answer.clears or ()),
    ]


def _category(item: ViewItem, copper: bool) -> str:
    """The style category an item paints with (``pcb_svg_fab``'s rules)."""

    kind = _kind(item)
    if copper:
        if kind == "pad_land":
            role = getattr(item, "role", None)
            return "smd_pads" if role == "smd_pad" else "through_hole_pads"
        if kind == "via_land":
            return "vias"
        if kind in ("route", "text_stroke", "text_outline"):
            return "copper_traces"
        return "copper_polygons"
    if not isinstance(getattr(item, "component", None), str):
        return "silkscreen_board_graphics"
    if getattr(item, "text_role", None) == "designator":
        return "silkscreen_designators"
    return "silkscreen_component_graphics"


def _runs(
    art: ViewArtwork,
    ctx: SvgFrame,
    ref: PcbLayerRef,
    items: Sequence[tuple[str, ViewItem]],
    namespace: str,
    color: str,
    *,
    own_layers: bool = False,
) -> str:
    """The category's items, each record's run one element (or group), in
    the renderer's source order; a plane's in the view's order, a record's
    neighbouring items one run. With ``own_layers`` (a film of several
    layers) each run is named and attributed as on its items' own layer."""

    runs: list[list[tuple[str, ViewItem]]] = []
    if ref.family == PcbLayerFamily.INTERNAL_PLANE:
        for key, item in items:
            if runs and _same_source(runs[-1][0][1], item):
                runs[-1].append((key, item))
            else:
                runs.append([(key, item)])
    else:
        by_source: dict[tuple[str, str], list[tuple[str, ViewItem]]] = {}
        for key, item in items:
            if not isinstance(item.source, str):
                runs.append([(key, item)])
                continue
            run = by_source.setdefault((item.source, _text(item.copy)), [])
            if not run:
                runs.append(run)
            run.append((key, item))
        runs.sort(key=lambda run: _order(run[0][1]))
    page = fab_page(ctx, color)
    used = {namespace}
    elements = [
        element
        for run in runs
        if (
            element := _run_element(
                art, ctx, ref, run, namespace, page, used, own_layers=own_layers
            )
        )
    ]
    return "\n".join(elements)


def _same_source(first: ViewItem, item: ViewItem) -> bool:
    return (
        isinstance(item.source, str)
        and item.source == first.source
        and item.copy == first.copy
    )


def _native(item: ViewItem) -> tuple[str, int]:
    """The record kind and index an item names, as the renderer names its
    native kinds; ``("source", -1)`` for a copy's item or none."""

    source = item.source
    if not isinstance(source, str) or isinstance(item.copy, str):
        return ("source", -1)
    match = _RECORD.fullmatch(source)
    if match is None:
        return ("source", -1)
    return (match.group(1).replace("_", "-"), int(match.group(2)))


def _record_kind(item: ViewItem) -> str:
    """The kind of record an item names, a copy's as its child board names
    it (its object type and primitive); ``source`` for none."""

    copy = _text(item.copy)
    record = _text(item.source).removeprefix(copy + "/") if copy else _text(item.source)
    match = _RECORD.fullmatch(record)
    return match.group(1).replace("_", "-") if match is not None else "source"


def source_object_type(source: str) -> str:
    """A record id's object type (``shapebased_region.3``:
    ``altium.pcb.shape_based_region``), ``altium.pcb.source`` for any other."""

    match = _RECORD.fullmatch(source)
    kind = match.group(1).replace("_", "-") if match is not None else ""
    return _OBJECT_TYPES.get(kind, "altium.pcb.source")


def _order(item: ViewItem) -> tuple[int, int]:
    kind, index = _native(item)
    return _RANKS.get(kind, len(_RANKS)), index


def _run_element(
    art: ViewArtwork,
    ctx: SvgFrame,
    ref: PcbLayerRef,
    run: Sequence[tuple[str, ViewItem]],
    namespace: str,
    page: SvgWriterOptions,
    used: set[str],
    *,
    own_layers: bool = False,
) -> str:
    key, first = run[0]
    # A film of several layers names a run as on its own layer and keeps the
    # film's key for its refs.
    named = PcbLayerRef.parse(key) if own_layers else ref
    hashed = ref.token if own_layers else key
    identity = _unique(f"{namespace}.{_run_identity(ctx, named, first)}", used)
    used.add(identity)
    attrs = _attributes(art, ctx, named, first, _record_kind(first), hashed, identity)
    return _run_markup(art, run, page, attrs)


def _run_identity(ctx: SvgFrame, ref: PcbLayerRef, first: ViewItem) -> str:
    """A run's id: its record's primitive id
    (``pcb-<kind>-<index>-L<layer>-main``); a copy's item
    ``<copy>/<kind>.<record>``, its record as the child board names it (a
    copy's source carries the copy)."""

    kind, index = _native(first)
    if index >= 0:
        layer = ctx.layer_identifier_for_ref(ref)
        suffix = f"-L{int(layer)}" if layer is not None else ""
        return f"pcb-{kind}-{index}{suffix}-main"
    copy, record = _text(first.copy), _text(first.source)
    if copy:
        return f"{copy}/{_kind(first)}.{record.removeprefix(copy + '/')}"
    return f"{_kind(first)}.{record}"


def _run_markup(
    art: ViewArtwork,
    run: Sequence[tuple[str, ViewItem]],
    page: SvgWriterOptions,
    attrs: str,
) -> str:
    """A run's one element carrying its attributes, or its elements in a
    group that carries them."""

    key, first = run[0]
    if len(run) == 1:
        single = svg_view_item_elements(art.query, key, first, page, attributes=attrs)
        if len(single) <= 1:
            return single[0] if single else ""
    elements = [
        element
        for layer_key, item in run
        for element in svg_view_item_elements(art.query, layer_key, item, page)
    ]
    if not elements:
        return ""
    return f"<g {attrs}>\n" + "\n".join(elements) + "\n</g>"


def _unique(identity: str, used: set[str]) -> str:
    if identity not in used:
        return identity
    count = 2
    while f"{identity}~{count}" in used:
        count += 1
    return f"{identity}~{count}"


def _layer_attrs_str(art: ViewArtwork, ctx: SvgFrame, ref: PcbLayerRef) -> str:
    key = ("layer_attrs", id(ctx), ref.token)
    cached = art.cache.get(key)
    if isinstance(cached, str):
        return cached
    values = ctx.layer_metadata_values_for_ref(ref)
    formatted = " ".join(
        f'{name}="{html.escape(value, quote=True)}"' for name, value in values.items()
    )
    art.cache[key] = formatted
    return formatted


def _net_attrs_str(art: ViewArtwork, net: str) -> str:
    key = ("net_attrs", net)
    cached = art.cache.get(key)
    if isinstance(cached, str):
        return cached
    parts = [
        f'data-net-index="{art.net_index[net]}"',
        f'data-net="{html.escape(net, quote=True)}"',
    ]
    for name, value in art.net_values[net].items():
        parts.append(f'{name}="{html.escape(value, quote=True)}"')
    formatted = " ".join(parts)
    art.cache[key] = formatted
    return formatted


def _component_attrs_str(art: ViewArtwork, component: str) -> str:
    key = ("comp_attrs", component)
    cached = art.cache.get(key)
    if isinstance(cached, str):
        return cached
    match = _RECORD.fullmatch(component)
    if match is None:
        formatted = ""
    else:
        parts = [f'data-component-index="{match.group(2)}"']
        for name, value in art.component_values.get(component, {}).items():
            parts.append(f'{name}="{html.escape(value, quote=True)}"')
        formatted = " ".join(parts)
    art.cache[key] = formatted
    return formatted


def _append_link_attrs(parts: list[str], art: ViewArtwork, item: ViewItem) -> None:
    net = item.net
    if isinstance(net, str) and net in art.net_index:
        parts.append(_net_attrs_str(art, net))
    component = getattr(item, "component", None)
    if isinstance(component, str) and not isinstance(item.copy, str):
        comp_attrs = _component_attrs_str(art, component)
        if comp_attrs:
            parts.append(comp_attrs)


def _append_item_attrs(
    parts: list[str],
    art: ViewArtwork,
    ref: PcbLayerRef,
    item: ViewItem,
    kind: str,
) -> None:
    pin = art.pin(item) if kind == "pad" else None
    if pin:
        escaped_pin = html.escape(pin, quote=True)
        parts.append(f'data-pad-designator="{escaped_pin}"')
        parts.append(f'data-pad-number="{escaped_pin}"')
    if kind == "polygon":
        net_val = item.net
        if isinstance(net_val, str) and net_val in art.net_index:
            parts.append(f'data-polygon-net="{art.net_index[net_val]}"')
        parts.append(f'data-polygon-layer="{html.escape(ref.token, quote=True)}"')
    _append_link_attrs(parts, art, item)


def _attributes(
    art: ViewArtwork,
    ctx: SvgFrame,
    ref: PcbLayerRef,
    item: ViewItem,
    kind: str,
    key: str,
    identity: str,
) -> str:
    """The run's attributes: its id, then, with metadata, its element key,
    object ref and type, object links, and its values (the renderer's
    ``source_attributes`` order)."""

    escaped_id = html.escape(identity)
    if not ctx.options.metadata:
        return f'id="{escaped_id}"'
    ref_uuid = view_object_ref(art.revision, key, item)
    object_type = _OBJECT_TYPES.get(kind, "altium.pcb.source")
    links_attr = (
        f"[{{&quot;object_ref&quot;:&quot;{ref_uuid}&quot;,"
        f"&quot;object_type&quot;:&quot;{object_type}&quot;,"
        "&quot;role&quot;:&quot;primary&quot;}]"
    )
    parts = [
        f'id="{escaped_id}"',
        f'data-element-key="{escaped_id}"',
        f'data-object-ref="{ref_uuid}"',
        f'data-object-type="{object_type}"',
        f'data-ir-object-links="{links_attr}"',
        f'data-primitive="{html.escape(kind, quote=True)}"',
    ]
    layer_attrs = _layer_attrs_str(art, ctx, ref)
    if layer_attrs:
        parts.append(layer_attrs)
    _append_item_attrs(parts, art, ref, item, kind)
    return " ".join(parts)


def _net_values(net: FabNet) -> dict[str, str]:
    """A net's ``data-net-uid``, ``data-net-classes`` and, its first class,
    ``data-net-class``."""

    values: dict[str, str] = {}
    if isinstance(net.unique_id, str) and net.unique_id:
        values["data-net-uid"] = net.unique_id
    classes = sorted(net.classes)
    if classes:
        values["data-net-classes"] = ";".join(classes)
        values["data-net-class"] = classes[0]
    return values


def _component_values(component: FabComponent) -> dict[str, str]:
    """A component's ``data-component`` (its designator) and
    ``data-component-uid``."""

    values: dict[str, str] = {}
    if component.designator:
        values["data-component"] = component.designator
    if isinstance(component.unique_id, str) and component.unique_id:
        values["data-component-uid"] = component.unique_id
    return values


def _fragment(
    namespace: str,
    content: str,
    art: ViewArtwork,
    ctx: SvgFrame,
    request: ArtworkRequest,
    *,
    copper: bool,
    clip: bool,
) -> str:
    """One category's fragment: its content, its copper masked by the holes
    through the layer, clipped to the board where asked (``clip``)."""

    if copper and request.clip_holes:
        content = _hole_masked(art, ctx, request.ref, namespace, content)
    if clip:
        content = _board_clipped(
            art, ctx, namespace, content, cutout_scope(request.styles)
        )
    return f'<g id="{html.escape(namespace, quote=True)}">\n{content}\n</g>'


def _hole_masked(
    art: ViewArtwork,
    ctx: SvgFrame,
    ref: PcbLayerRef,
    namespace: str,
    content: str,
) -> str:
    """The content under a mask of the holes that pass through the layer."""

    page = fab_page(ctx, "#000000")
    cache = (ref.token, page.origin_nm, page.decimal_digits)
    holes = art.masks.get(cache)
    if holes is None:
        holes = svg_hole_elements(art.query, page, select=_through(art, ref.token))
        art.masks[cache] = holes
    if not holes:
        return content
    identity = namespace + ".holes"
    width, height = ctx.fmt(ctx.width_mm), ctx.fmt(ctx.height_mm)
    definition = "\n".join(
        (
            f'<mask id="{html.escape(identity, quote=True)}" maskUnits="userSpaceOnUse" '
            f'x="0" y="0" width="{width}" height="{height}">',
            f'<rect x="0" y="0" width="{width}" height="{height}" fill="#FFFFFF"/>',
            *holes,
            "</mask>",
        )
    )
    return (
        f"<defs>{definition}</defs>"
        f'<g mask="url(#{html.escape(identity, quote=True)})">{content}</g>'
    )


def _through(art: ViewArtwork, key: str) -> Callable[[FabHole], bool]:
    """Whether a hole shows on the copper layer ``key``: its drill pair spans
    it and, for a pad's hole, the pad has a land there (pcb-svg's rule: a
    hole cuts only the copper of a pad it is drilled through)."""

    at = art.copper_index.get(key)
    lands = {
        (item.source, item.copy)
        for item in art.query.layer(key).lands or ()
        if item.kind == "pad_land"
    }

    def keep(hole: FabHole) -> bool:
        if at is None:
            return False
        if hole.role == "pad" and (hole.source, hole.copy) not in lands:
            return False
        return spans_key(art, hole, key)

    return keep


def spans_key(art: ViewArtwork, hole: FabHole, key: str) -> bool:
    """Whether the hole's drill pair spans the copper key ``key``."""

    at = art.copper_index.get(key)
    span = art.spans.get(hole.drill_pair)
    if at is None or span is None:
        return False
    ends = [art.copper_index.get(end) for end in span]
    if None in ends:
        return False
    low, high = sorted(int(end) for end in ends if end is not None)
    return low <= at <= high


def hole_link_values(
    art: ViewArtwork, hole: FabHole, land: FabLand | None
) -> dict[str, str]:
    """A hole's net's attributes, then its pad's or via's component's (the
    board's own), the component from the record's land."""

    values: dict[str, str] = {}
    net = hole.net
    if isinstance(net, str) and net in art.net_index:
        values["data-net-index"] = str(art.net_index[net])
        values["data-net"] = net
        values.update(art.net_values[net])
    owner = art.pin_owners.get(hole.source) if isinstance(hole.source, str) else None
    component = owner[0] if owner is not None else land.component if land else None
    if not isinstance(component, str) or isinstance(hole.copy, str):
        return values
    match = _RECORD.fullmatch(component)
    if match is not None:
        values["data-component-index"] = match.group(2)
        values.update(art.component_values.get(component, {}))
    return values


def _board_clipped(
    art: ViewArtwork,
    ctx: SvgFrame,
    namespace: str,
    content: str,
    scope: str = "all",
) -> str:
    """The content masked to the board: its outline, less its cutouts, the
    interior ones alone with ``scope: interior`` (``interior_cutouts``).

    Each cutout is painted out on its own, so cutouts that coincide, overlap
    or cross the outline cut their union; one even-odd path of the outline
    and every cutout would put the board back where two of them overlap."""

    paths = svg_profile_paths(art.query, fab_page(ctx))
    if paths is None:
        return content
    outer, cutouts = paths
    if scope == "interior":
        kept_indices = {
            idx for idx, _, _ in interior_cutouts(art.query, scope="interior")
        }
        cutouts = tuple(path for idx, path in enumerate(cutouts) if idx in kept_indices)
    mask_id = html.escape(namespace + ".board-clip", quote=True)
    width, height = ctx.fmt(ctx.width_mm), ctx.fmt(ctx.height_mm)
    shapes = "".join(
        f'<path d="{html.escape(data)}" fill="{fill}" fill-rule="evenodd"/>'
        for data, fill in ((outer, "#FFFFFF"), *((cut, "#000000") for cut in cutouts))
    )
    return (
        f'<defs><mask id="{mask_id}" maskUnits="userSpaceOnUse" '
        f'x="0" y="0" width="{width}" height="{height}">{shapes}</mask></defs>'
        f'<g mask="url(#{mask_id})">{content}</g>'
    )


def _kind(item: ViewItem) -> str:
    """An item's kind; a plane's clear, which states none, ``plane_clear``."""

    return str(getattr(item, "kind", "plane_clear"))


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""
