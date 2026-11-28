"""The layer matrix of a board's Fab view (``FabView.layers()``): one row
(``FabLayer``) for every layer key the view answers.

``read_rows`` lists the drawn keys in the order the view reads their
items: the stack's layers as the view walks them (a mask or paste layer's
numbered films after it), the standard surfaces the stack lacks, the
mechanical layers, the keep-out layer, the pad masters, then each drill
pair's guide and drawing. ``layer_matrix`` puts them in Altium's IPC-2581
layer order (``order_matrix``, contract 2.4 and 2.12), ``PROFILE`` and
``ROUT`` last, and adds the rows derived from them: each plane's
``PLANE<n>COPPER`` after it, each mask's cover after its films and each
``DIELECTRIC<n>`` at its stack row. The Rust twin is ``view/layers.rs``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, cast

from msgspec import UNSET, UnsetType

from altium_monkey.altium_pcb_enums import PcbLayer
from altium_monkey.altium_pcb_layer_context import (
    PcbLayerContext,
    PcbPhysicalRowFamily,
)
from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.fab.view.output_layers import physical_copper_stack
from altium_monkey.fab.view.surface_films import face_groups, surface_film_face
from altium_monkey.fab_view_contracts.generated import (
    FabLayer,
    FabLayerRole,
    FabLayerSide,
)

if TYPE_CHECKING:
    from altium_monkey.altium_pcb_layer_context import PcbLayerFace
    from altium_monkey.fab.view.drill_films import DrillFilmKind
    from altium_monkey.fab.view.output_layers import ManufacturingLayerOccurrence
    from altium_monkey.fab.view.pcb_fab_view import PcbFabView
    from altium_monkey.fab.view.surface_films import PcbSurfaceFilm

# The keep-out layer, by Altium's name and token.
KEEPOUT_NAME = "Keep-Out Layer"
KEEPOUT_KEY = "KEEPOUT"
# The drill guide and drill drawing layers: a film's key is the layer's token
# and its pair's number (DRILLGUIDE1 for .GG1); what is placed on the layer
# itself is reported once, under the layer's own name and token.
DRILL_FILM_KINDS: tuple[DrillFilmKind, ...] = ("drill_guide", "drill_drawing")
DRILL_LAYER_KEYS = {"drill_guide": "DRILLGUIDE", "drill_drawing": "DRILLDRAWING"}
# The pad masters (Altium's .GPT and .GPB): the pad lands of each outer
# copper layer, by the pad master's own token, its name, side and copper
# layer.
PAD_MASTERS: tuple[tuple[str, str, FabLayerSide, PcbLayer], ...] = (
    ("TOPPADMASTER", "Top Pad Master", "top", PcbLayer.TOP),
    ("BOTTOMPADMASTER", "Bottom Pad Master", "bottom", PcbLayer.BOTTOM),
)
PAD_MASTER_KEYS = frozenset(key for key, *_ in PAD_MASTERS)
# Altium's standard layers, whose Gerbers it writes for every board (every
# Altium reference Gerber set holds these eight files): a layer the board's
# stack does not list is stated under Altium's default name, with what is
# placed on it, if anything.
STANDARD_LAYERS: tuple[tuple[PcbLayer, FabLayerRole, FabLayerSide, str], ...] = (
    (PcbLayer.TOP, "conductor", "top", "Top Layer"),
    (PcbLayer.BOTTOM, "conductor", "bottom", "Bottom Layer"),
    (PcbLayer.TOP_OVERLAY, "silkscreen", "top", "Top Overlay"),
    (PcbLayer.BOTTOM_OVERLAY, "silkscreen", "bottom", "Bottom Overlay"),
    (PcbLayer.TOP_PASTE, "paste", "top", "Top Paste"),
    (PcbLayer.BOTTOM_PASTE, "paste", "bottom", "Bottom Paste"),
    (PcbLayer.TOP_SOLDER, "solder_mask", "top", "Top Solder"),
    (PcbLayer.BOTTOM_SOLDER, "solder_mask", "bottom", "Bottom Solder"),
)
# The profile film's row (Altium's .GM) and the board-edge rout's.
PROFILE_KEY = "PROFILE"
PROFILE_NAME = "Profile"
ROUT_KEY = "ROUT"
ROUT_NAME = "Board Edge Rout"
# The derived keys' suffixes: a plane's positive copper and a mask's cover.
PLANE_COPPER_SUFFIX = "COPPER"
COVER_SUFFIX = "COVER"
# The solder masks a cover is derived from, with the copper layer of their face.
COVERED_MASKS: tuple[tuple[PcbLayer, PcbLayer], ...] = (
    (PcbLayer.TOP_SOLDER, PcbLayer.TOP),
    (PcbLayer.BOTTOM_SOLDER, PcbLayer.BOTTOM),
)
DIELECTRIC_PREFIX = "DIELECTRIC"
# The roles of rows the view adds to the items' matrix (a0 states none).
VIEW_ONLY_ROLES = frozenset({"plane_copper", "mask_cover", "dielectric", "rout"})
# The layers of the stack in the matrix's order (2.4): copper, masks,
# pastes and overlays; and the first coverlay outline layer (Mechanical
# 64530 and up, two per substack).
_STACK_ROLES = frozenset({"conductor", "solder_mask", "paste", "silkscreen"})
_FIRST_COVERLAY_OUTLINE = 64530
# The roles the matrix places after the stack in an order of their own.
_PLACED_ROLES = frozenset(
    {"keepout", "mechanical", "pad_master", "drill_drawing", "drill_guide"}
)


def stack_substack_order(
    context: PcbLayerContext, *, service: bool = False
) -> list[int]:
    """The board's substacks the stackup states, service substacks aside
    (or, with ``service``, its service substacks alone): its primary one,
    then each board region's, then any other, each once."""

    kind = [item.id for item in context.substacks if item.is_service == service]
    order: list[int] = []
    for substack in (
        context.primary,
        *(region.substack for region in context.board_regions),
        *kind,
    ):
        if substack is not None and substack in kind and substack not in order:
            order.append(substack)
    return order


def mechanical_layers(view: PcbFabView) -> list[tuple[PcbLayerRef, str]]:
    """The board's mechanical layers (``PcbFabView._mechanical_layers``), each
    with its display name."""

    refs = view._mechanical_layers()
    names: dict[PcbLayerRef, str] = {}
    for occurrence in view._output_layers(requested_layer_refs=refs):
        ref = occurrence.layer.layer_ref
        if occurrence.material_role == "mechanical" and ref is not None:
            names.setdefault(ref, occurrence.layer.display_name)
    return [(ref, names.get(ref, f"Mechanical {ref.number}")) for ref in refs]


def is_numbered_film(layer: FabLayer) -> bool:
    """Whether a row is a mask or paste layer's numbered substack film."""

    return layer.role in ("solder_mask", "paste") and not isinstance(
        layer.base, UnsetType
    )


class _FilmSubstacks:
    """The stackup ids of the substacks whose face a mask or paste film
    covers (contract 2.12): its group's, or on a face whose substacks all
    face it with one layer, all of them; stated on a board of several
    substacks only."""

    def __init__(self, view: PcbFabView) -> None:
        self._view = view
        self._ids: dict[int, str] | None = None

    def _stated(self) -> dict[int, str]:
        """Each substack's stackup id on a board of several; empty on a
        board of one."""

        if self._ids is None:
            order = stack_substack_order(self._view._pcbdoc.layers())
            self._ids = (
                {substack: f"substack.{n}" for n, substack in enumerate(order, 1)}
                if len(order) > 1
                else {}
            )
        return self._ids

    def of(
        self, ref: PcbLayerRef, films: Sequence[PcbSurfaceFilm], number: int
    ) -> tuple[str, ...] | UnsetType:
        face = surface_film_face(ref)
        stated = self._stated() if face is not None else {}
        if face is None or not stated:
            return UNSET
        held = (
            films[number].substacks
            if films
            else _face_substacks(self._view._pcbdoc.layers(), face)
        )
        ids = tuple(stated[substack] for substack in stated if substack in held)
        return ids or UNSET


def _face_substacks(context: PcbLayerContext, face: PcbLayerFace) -> frozenset[int]:
    """A face's substacks where all of them face it with one layer; none
    otherwise."""

    groups = face_groups(context, face)
    return next(iter(groups.values()))[1] if len(groups) == 1 else frozenset()


def _copper_stack(view: PcbFabView) -> list[PcbLayerRef]:
    """Each copper layer's place in the board's physical stack, from 1 at
    the top; a board of several substacks lists a layer once."""

    stack = list(physical_copper_stack(view._resolved_stack()))
    if not stack:
        for occurrence in view._output_layers():
            ref = occurrence.layer.layer_ref
            if (
                occurrence.material_role == "conductor"
                and ref is not None
                and ref not in stack
            ):
                stack.append(ref)
    return stack


def _walked_rows(
    view: PcbFabView,
    occurrence: ManufacturingLayerOccurrence,
    ref: PcbLayerRef,
    stack: list[PcbLayerRef],
    substacks: _FilmSubstacks,
) -> list[FabLayer]:
    """One walked layer's row, a mask or paste layer's numbered films after
    it, each a layer of its own key under the layer's name (Altium's
    .GTS1)."""

    role = cast(FabLayerRole, occurrence.material_role)
    negative = occurrence.film_baseline == "profile"
    name = occurrence.layer.display_name
    films = view._surface_films(ref)
    conductor = role == "conductor" and ref in stack
    rows = [
        FabLayer(
            key=ref.token,
            name=name,
            role=role,
            side=occurrence.side,
            polarity="negative" if negative else "positive",
            copper_index=stack.index(ref) + 1 if conductor else UNSET,
            # A plane's film starts from the profile (contract 2.13).
            film_start="profile" if negative else UNSET,
            substacks=substacks.of(ref, films, 0),
        )
    ]
    rows.extend(
        FabLayer(
            key=f"{ref.token}{film.number}",
            name=name,
            role=role,
            side=occurrence.side,
            polarity="positive",
            base=ref.token,
            substacks=substacks.of(ref, films, film.number),
        )
        for film in films[1:]
    )
    return rows


def _stack_rows(view: PcbFabView) -> list[FabLayer]:
    """The stack's layers as the view walks them, each once (a board of
    several substacks lists a layer once per substack), then the standard
    surfaces it lacks."""

    stack = _copper_stack(view)
    substacks = _FilmSubstacks(view)
    rows: list[FabLayer] = []
    read: set[str] = set()
    for occurrence in view._output_layers():
        ref = occurrence.layer.layer_ref
        if ref is not None and ref.token not in read:
            read.add(ref.token)
            rows.extend(_walked_rows(view, occurrence, ref, stack, substacks))
    for legacy, role, side, name in STANDARD_LAYERS:
        token = PcbLayerRef.from_legacy(legacy).token
        if token not in read:
            read.add(token)
            rows.append(
                FabLayer(
                    key=token, name=name, role=role, side=side, polarity="positive"
                )
            )
    return rows


def read_rows(view: PcbFabView) -> tuple[FabLayer, ...]:
    """The drawn keys' rows in the order the view reads their items:
    the stack (``_stack_rows``), the mechanical layers, the keep-out layer,
    the pad masters, then each drill pair's guide and drawing."""

    rows = _stack_rows(view)
    for ref, name in mechanical_layers(view):
        rows.append(
            FabLayer(
                key=ref.token,
                name=name,
                role="mechanical",
                side="none",
                polarity="positive",
            )
        )
    rows.append(
        FabLayer(
            key=KEEPOUT_KEY,
            name=KEEPOUT_NAME,
            role="keepout",
            side="none",
            polarity="positive",
        )
    )
    for key, name, side, legacy in PAD_MASTERS:
        rows.append(
            FabLayer(
                key=key,
                name=name,
                role="pad_master",
                side=side,
                polarity="positive",
                base=PcbLayerRef.from_legacy(legacy).token,
            )
        )
    for pair in view._drill_pairs():
        for kind in DRILL_FILM_KINDS:
            rows.append(
                FabLayer(
                    key=f"{DRILL_LAYER_KEYS[kind]}{pair.number}",
                    name=pair.film_name(kind),
                    role=kind,
                    side="none",
                    polarity="positive",
                    base=DRILL_LAYER_KEYS[kind],
                    drill_pair=pair.number,
                )
            )
    return tuple(rows)


def _base(layer: FabLayer) -> str:
    return layer.key if isinstance(layer.base, UnsetType) else layer.base


def _number(key: str, prefix: str) -> int:
    digits = key.removeprefix(prefix)
    return int(digits) if digits.isdigit() else 0


def _row_positions(context: PcbLayerContext) -> dict[str, int]:
    """Each layer's first physical row, by its token."""

    position: dict[str, int] = {}
    for row in context.physical_rows:
        if row.layer is not None and row.substacks:
            position.setdefault(context.layer(row.layer).token, len(position))
    return position


def _layer_places(context: PcbLayerContext) -> dict[str, int]:
    """Each layer's place in the context's layer order, by its token."""

    return {layer.ref.token: index for index, layer in enumerate(context.layers)}


def _stack_order(view: PcbFabView, stackish: list[FabLayer]) -> list[FabLayer]:
    """The stack layers in stack order on a board whose context holds more
    than one substack, the fixed surfaces no substack holds a row for after
    them (``order_matrix``, item 1)."""

    context = view._pcbdoc.layers()
    if not any(substack.source_ref for substack in context.substacks):
        return stackish
    position = _row_positions(context)
    # A copper layer no row holds (a Bottom Layer, for example) keeps its
    # walk place; only the fixed surfaces move after the stack.
    held = [
        layer
        for layer in stackish
        if _base(layer) in position or layer.role == "conductor"
    ]
    if len(context.substacks) > 1:
        held.sort(key=lambda layer: position.get(_base(layer), len(position)))
    place = _layer_places(context)
    rowless = sorted(
        (layer for layer in stackish if layer not in held),
        key=lambda layer: (
            0 if layer.side == "top" else 1,
            place.get(_base(layer), len(place)),
        ),
    )
    return held + rowless


def _mechanical_order(
    view: PcbFabView, mechanical: list[FabLayer]
) -> tuple[list[FabLayer], list[FabLayer]]:
    """The mechanical layers by number, and the coverlay outline layers
    (64530 and up) in the context's layer order."""

    place = _layer_places(view._pcbdoc.layers())
    ordinary = [
        layer
        for layer in mechanical
        if _number(layer.key, "MECHANICAL") < _FIRST_COVERLAY_OUTLINE
    ]
    coverlays = [layer for layer in mechanical if layer not in ordinary]
    ordinary.sort(key=lambda layer: _number(layer.key, "MECHANICAL"))
    coverlays.sort(key=lambda layer: place.get(layer.key, len(place)))
    return ordinary, coverlays


def _by_pair(layers: list[FabLayer], kind: DrillFilmKind) -> list[FabLayer]:
    """A drill film kind's layers in pair order."""

    found = [layer for layer in layers if layer.role == kind]
    found.sort(key=lambda layer: _number(layer.key, DRILL_LAYER_KEYS[kind]))
    return found


def order_matrix(view: PcbFabView, rows: Iterable[FabLayer]) -> list[FabLayer]:
    """The layer matrix in Altium's IPC-2581 layer order (contract 2.4,
    2.12), the same in Rust (view/layers.rs, drill_films.rs):

    1. The stack layers (copper, masks, pastes, overlays), each mask or
       paste layer's numbered films after it. On a board whose context
       holds more than one substack, in stack order (each layer's first
       physical row): the top surfaces, the copper by physical row, the
       bottom surfaces, every substack's interleaved; else in walk order.
       On a board saving its stack, the fixed surfaces no substack holds a
       row for follow, the top side's then the bottom side's, each in the
       context's layer order (overlays after the Bottom Paste); a legacy
       board, saving no stack, keeps them where its walk puts them.
    2. The Keep-Out layer, before every mechanical layer.
    3. The mechanical layers by number, then the coverlay outline layers in
       the context's layer order (for example 64540, 64541, 64532, 64533).
    4. Any other layer as read, then the pad masters, then every drill
       pair's drawing in pair order, then every pair's guide."""

    listed = list(rows)
    stackish = _stack_order(
        view, [layer for layer in listed if layer.role in _STACK_ROLES]
    )
    others = [layer for layer in listed if layer.role not in _STACK_ROLES]

    def of_role(role: str) -> list[FabLayer]:
        return [layer for layer in others if layer.role == role]

    ordinary, coverlays = _mechanical_order(view, of_role("mechanical"))
    rest = [layer for layer in others if layer.role not in _PLACED_ROLES]
    return [
        *stackish,
        *of_role("keepout"),
        *ordinary,
        *coverlays,
        *rest,
        *of_role("pad_master"),
        *_by_pair(others, "drill_drawing"),
        *_by_pair(others, "drill_guide"),
    ]


def _derived_rows(rows: Sequence[FabLayer]) -> dict[str, list[FabLayer]]:
    """Each plane's positive copper and each solder mask's cover, by the
    key of the row they follow."""

    after: dict[str, list[FabLayer]] = {}
    for row in rows:
        if row.role == "conductor" and row.polarity == "negative":
            after.setdefault(row.key, []).append(
                FabLayer(
                    key=f"{row.key}{PLANE_COPPER_SUFFIX}",
                    name=row.name,
                    role="plane_copper",
                    side=row.side,
                    polarity="positive",
                    base=row.key,
                    copper_index=row.copper_index,
                )
            )
    keys = {row.key: row for row in rows}
    for mask, _ in COVERED_MASKS:
        token = PcbLayerRef.from_legacy(mask).token
        found = keys.get(token)
        if found is not None:
            after.setdefault(token, []).append(
                FabLayer(
                    key=f"{token}{COVER_SUFFIX}",
                    name=found.name,
                    role="mask_cover",
                    side=found.side,
                    polarity="negative",
                    base=token,
                    film_start="profile",
                )
            )
    return after


def _dielectric_rows(
    view: PcbFabView, keys: set[str]
) -> list[tuple[FabLayer, str | None, str | None]]:
    """Each dielectric stack row as ``DIELECTRIC<n>``, numbered from 1 in the
    stackup's row order, with the key of the nearest stack row above it and
    below it that the matrix holds (None for none)."""

    context = view._pcbdoc.layers()
    members = set(stack_substack_order(context))
    rows = [row for row in context.physical_rows if set(row.substacks) & members]
    tokens = [_row_token(context, row.layer, keys) for row in rows]
    found: list[tuple[FabLayer, str | None, str | None]] = []
    for index, row in enumerate(rows):
        if row.family != PcbPhysicalRowFamily.DIELECTRIC:
            continue
        layer = FabLayer(
            key=f"{DIELECTRIC_PREFIX}{len(found) + 1}",
            name=row.name,
            role="dielectric",
            side="internal",
            polarity="positive",
        )
        found.append(
            (layer, _first(reversed(tokens[:index])), _first(tokens[index + 1 :]))
        )
    return found


def _row_token(
    context: PcbLayerContext, layer: int | None, keys: set[str]
) -> str | None:
    """The key of a physical row's layer, where the matrix holds it."""

    if layer is None:
        return None
    token = context.layer(layer).token
    return token if token in keys else None


def _first(tokens: Iterable[str | None]) -> str | None:
    return next((token for token in tokens if token is not None), None)


def _group(layer: FabLayer) -> str:
    """The row a matrix row belongs with: a numbered film its layer's."""

    return _base(layer) if is_numbered_film(layer) else layer.key


def _placed(
    rows: Sequence[FabLayer],
    after: dict[str, list[FabLayer]],
    before: dict[str, list[FabLayer]],
) -> list[FabLayer]:
    """The rows with each group's derived rows before its first row and
    after its last, each once."""

    after, before = dict(after), dict(before)
    placed: list[FabLayer] = []
    for index, row in enumerate(rows):
        group = _group(row)
        if index == 0 or _group(rows[index - 1]) != group:
            placed.extend(before.pop(group, ()))
        placed.append(row)
        if index + 1 == len(rows) or _group(rows[index + 1]) != group:
            placed.extend(after.pop(group, ()))
    return placed


def layer_matrix(
    view: PcbFabView, read: Sequence[FabLayer] | None = None
) -> tuple[FabLayer, ...]:
    """The board's layer matrix: the read rows in Altium's order
    (``order_matrix``), then ``PROFILE`` and ``ROUT``; each plane's
    ``PLANE<n>COPPER`` after it, each solder mask's cover after its films
    and each ``DIELECTRIC<n>`` after the stack row above it (before the one
    below a dielectric at the top). ``read`` is ``read_rows``, when the
    caller holds it."""

    rows = order_matrix(view, read if read is not None else read_rows(view))
    rows.append(
        FabLayer(
            key=PROFILE_KEY,
            name=PROFILE_NAME,
            role="profile",
            side="none",
            polarity="positive",
        )
    )
    rows.append(
        FabLayer(
            key=ROUT_KEY, name=ROUT_NAME, role="rout", side="none", polarity="positive"
        )
    )
    after = _derived_rows(rows)
    before: dict[str, list[FabLayer]] = {}
    groups = {_group(row) for row in rows}
    for layer, above, below in _dielectric_rows(view, groups):
        if above is not None:
            after.setdefault(above, []).append(layer)
        elif below is not None:
            before.setdefault(below, []).append(layer)
    return tuple(_placed(rows, after, before))


def rows_by_key(rows: Iterable[FabLayer]) -> dict[str, FabLayer]:
    """The rows by key, the first of a key kept."""

    found: dict[str, FabLayer] = {}
    for row in rows:
        found.setdefault(row.key, row)
    return found


__all__ = [
    "COVERED_MASKS",
    "COVER_SUFFIX",
    "DIELECTRIC_PREFIX",
    "DRILL_FILM_KINDS",
    "DRILL_LAYER_KEYS",
    "KEEPOUT_KEY",
    "KEEPOUT_NAME",
    "PAD_MASTERS",
    "PAD_MASTER_KEYS",
    "PLANE_COPPER_SUFFIX",
    "PROFILE_KEY",
    "PROFILE_NAME",
    "ROUT_KEY",
    "ROUT_NAME",
    "STANDARD_LAYERS",
    "VIEW_ONLY_ROLES",
    "is_numbered_film",
    "layer_matrix",
    "mechanical_layers",
    "order_matrix",
    "read_rows",
    "rows_by_key",
    "stack_substack_order",
]
