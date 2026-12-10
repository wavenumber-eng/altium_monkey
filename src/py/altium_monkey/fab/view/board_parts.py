"""A Fab view's board parts: the answers that are not a layer's items,
each read once from the draw stage and kept on the view.

- ``holes()``: every drilled hole with its drill pair, role, drill (how
  the NC drill makes it) and the hole it lies ``within``, if any
  (``holes_within_holes``).
- ``counterholes()``: every pad's counterbores and countersinks, with the
  drill pair of their span.
- ``profile()``: the board's outline and cutouts as saved.
- ``repeats()``: each copy of a child board, with the child's step.
- ``board()``: this view's step (``s0``), its file and its user origin.

A part keeps each item's draw item beside it (``*Part.entries``), the
private side table the view names its items from.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from msgspec import UNSET

from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.altium_record_pcb__pad import AltiumPcbPad
from altium_monkey.altium_record_pcb__via import AltiumPcbVia
from altium_monkey.fab.geometry.placed import (
    PlacedShapeError,
    PlacedHole,
    holes_within_holes,
    shape_from_geometry,
)
from altium_monkey.fab.view.embedded_boards import (
    board_copy_profiles,
    board_occurrences,
    child_board_view,
)
from altium_monkey.fab.view.layer_matrix import STANDARD_LAYERS, mechanical_layers
from altium_monkey.fab.view.slot_chords import slot_cavity
from altium_monkey.fab.view.normalize import (
    coordinate_nm,
    given,
    net_name,
    place_ring,
    round_nm,
    SourceIds,
    source_ids,
    stated_placement,
)
from altium_monkey.fab.view.units import pcb_internal_to_nm, pcb_mils_to_nm
from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.fab_view_contracts.generated import (
    FabBoard,
    FabCounterhole,
    FabCutout,
    FabDrill,
    FabDrillPair,
    FabFileIdentity,
    FabFontReport,
    FabHole,
    FabHoleRole,
    FabProfile,
    FabRepeat,
    FabRepeatArray,
    FabTolerance,
    FabViaProtection,
    FabViaProtectionType,
)
from altium_monkey.geom.generated import (
    Coordinate2D,
    GeomAffine2D,
    GeomArea2D,
    GeomCapsule2D,
    GeomDisk2D,
    GeomRectangle2D,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.counterholes import DrawnCounterhole
    from altium_monkey.fab.view.embedded_boards import PcbBoardOccurrence
    from altium_monkey.fab.view.pcb_fab_view import (
        PcbFabDiagnostic,
        PcbFabView,
        DrawnHole,
    )
    from altium_monkey.fab.view.queries import FabView

# A view item the parts cannot state: left out, the rest kept.
ITEM_NOT_STATED = "item_not_stated"
USER_ORIGIN_UNAVAILABLE = "user_origin_unavailable"
# The board's own step; a child view's own is its ``s0`` too.
FIRST_STEP = "s0"
# A hole the NC drill does not drill: here, one of a shape it cannot
# make.
INVALID_HOLE = "invalid_hole"
# A rectangular hole whose sides differ by this or less is square.
_SQUARE_HOLE_TOLERANCE_NM = 100


def layer_names(view: FabView) -> dict[str, str]:
    """Each layer's display name by its token, as a hole's span names it:
    the walked layers', then the standard surfaces' and the mechanical
    layers' the walk lacks, then any other layer of the board's context."""

    draw = view._draw
    names: dict[str, str] = {}
    for occurrence in draw._output_layers():
        names[occurrence.layer.ref.token] = occurrence.layer.name
    for legacy, _, _, name in STANDARD_LAYERS:
        names.setdefault(PcbLayerRef.from_legacy(legacy).token, name)
    for ref, name in mechanical_layers(draw):
        names.setdefault(ref.token, name)
    for layer in draw._pcbdoc.layers().layers:
        names.setdefault(layer.ref.token, layer.name)
    return names


def hole_drill(geometry: GeomArea2D, transform: GeomAffine2D) -> FabDrill | None:
    """How Altium's NC drill makes a hole (a hole's ``drill``): a disk is a hit
    of its diameter; a capsule a slot, routed between its cap centres with
    a tool its width; a rectangle whose sides differ by 100 nm or less a
    hit of a tool the mean of its sides; any other rectangle routed along
    its long axis, half its short side in from each end, with a tool its
    short side. The rout's ends are placed on the board. Another shape
    has none: Excellon cannot drill it."""

    def placed(x: float, y: float) -> Coordinate2D:
        t = transform
        return coordinate_nm((t.a * x + t.c * y + t.tx, t.b * x + t.d * y + t.ty))

    if isinstance(geometry, GeomDisk2D):
        return FabDrill(form="round", tool=2 * geometry.radius)
    if isinstance(geometry, GeomCapsule2D):
        if geometry.length <= geometry.width:
            return FabDrill(form="round", tool=max(geometry.length, geometry.width))
        cx, cy = float(geometry.center.x), float(geometry.center.y)
        reach = (geometry.length - geometry.width) / 2.0
        return FabDrill(
            form="slot",
            tool=geometry.width,
            rout=(placed(cx - reach, cy), placed(cx + reach, cy)),
        )
    if isinstance(geometry, GeomRectangle2D):
        return _rect_drill(geometry, placed)
    return None


def _rect_drill(
    geometry: GeomRectangle2D, placed: Callable[[float, float], Coordinate2D]
) -> FabDrill:
    width, height = geometry.width, geometry.height
    if abs(width - height) <= _SQUARE_HOLE_TOLERANCE_NM:
        return FabDrill(form="square", tool=round_nm((width + height) / 2.0))
    cx, cy = float(geometry.center.x), float(geometry.center.y)
    short = min(width, height)
    reach = (max(width, height) - short) / 2.0
    ends = (
        (placed(cx - reach, cy), placed(cx + reach, cy))
        if width > height
        else (placed(cx, cy - reach), placed(cx, cy + reach))
    )
    return FabDrill(form="rect", tool=short, rout=ends)


def span_key(first: str, last: str) -> tuple[str, str]:
    """A drill span's end layers in one order: a pair's two layers name a
    span, not a direction, so a pair holds a span whichever end the pair or
    the hole states first."""

    return (first, last) if first <= last else (last, first)


def hole_id(item_id: str) -> str:
    """A hole's id from its draw item's: its record's (``pad.12``,
    ``via.3``), a back drill's ``via.3.backdrill.top``, a copy's prefixed
    by the copy."""

    copy, _, own = item_id.rpartition("/")
    own = own.removeprefix("hole.")
    if own.startswith("backdrill."):
        _, via, side = own.split(".", 2)
        own = f"via.{via}.backdrill.{side}"
    return f"{copy}/{own}" if copy else own


@dataclass(frozen=True, slots=True)
class HoleEntry:
    """One drawn hole of the draw: its item, or why it is not stated, and
    its span's names."""

    drawn: DrawnHole
    item: FabHole | None
    why: str | None
    span: tuple[str, str]


@dataclass(frozen=True, slots=True)
class HolesPart:
    """The holes (``items``, in draw order), each drawn hole beside its
    item, and the diagnostics of the holes' draw."""

    items: tuple[FabHole, ...]
    entries: tuple[HoleEntry, ...]
    diagnostics: tuple[PcbFabDiagnostic, ...]

    def notes(self) -> list[PcbFabDiagnostic]:
        """Each hole the view leaves out (no item), in draw order, as the
        error ``item_not_stated``, naming its record."""

        return [
            _left_out(entry.drawn, entry.why or "")
            for entry in self.entries
            if entry.item is None
        ]


def _left_out(item: DrawnHole | DrawnCounterhole, why: str) -> PcbFabDiagnostic:
    """A hole or counterhole the view leaves out, as ``item_not_stated``."""

    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic

    copy = getattr(item, "board_copy", None)
    return PcbFabDiagnostic(
        ITEM_NOT_STATED,
        "error",
        f"{getattr(item, 'id', '')} is not stated in the Fab view: {why}",
        None,
        getattr(item, "source_object", None),
        copy if isinstance(copy, str) else None,
    )


def holes_part(view: FabView) -> HolesPart:
    """Every hole the draw places, with its drill pair (Altium's numbering,
    by span and pair type), its role, how the NC drill makes it, and the
    hole of its board and span it lies within, if any. A hole whose span no
    pair holds is left out. A hole of a shape the NC drill cannot make
    states no drill, with an ``invalid_hole`` error: it is not drilled."""

    draw = view._draw
    holes = draw._holes()
    ids = source_ids(draw)
    names = view._part("layer_names", layer_names)
    numbers = {
        (span_key(pair.span[0].token, pair.span[1].token), pair.kind): pair.number
        for pair in draw._drill_pairs()
    }
    entries: list[HoleEntry] = []
    notes: list[PcbFabDiagnostic] = []
    chords = view._context.outline_arcs == "altium_chords"
    for item in holes.items:
        span = (
            names.get(item.span[0].token, item.span[0].token),
            names.get(item.span[1].token, item.span[1].token),
        )
        pair = numbers.get(
            (span_key(item.span[0].token, item.span[1].token), item.pair)
        )
        if pair is None:
            entries.append(HoleEntry(item, None, "no drill pair holds its span", span))
            continue
        hole = _hole(item, pair, ids, chords=chords)
        if hole.drill is UNSET:
            notes.append(_not_drillable(item, hole))
        entries.append(HoleEntry(item, hole, None, span))
    entries = _within(entries)
    items = tuple(entry.item for entry in entries if entry.item is not None)
    return HolesPart(items, tuple(entries), (*holes.diagnostics, *notes))


def _not_drillable(item: DrawnHole, hole: FabHole) -> PcbFabDiagnostic:
    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic

    return PcbFabDiagnostic(
        INVALID_HOLE,
        "error",
        f"Hole {hole.id} is a {type(hole.shape).__name__}, a shape the NC drill "
        "cannot make (a round hole, a slot or a rectangle): it states no drill "
        "and is not drilled.",
        source_object=item.source_object,
        board_copy=item.board_copy,
    )


def _hole(item: DrawnHole, pair: int, ids: SourceIds, *, chords: bool) -> FabHole:
    """A drawn hole as the view states it; with ``chords``, a slot's cavity
    outline as Altium's chords (``slot_chords``)."""

    copy = item.board_copy
    placement = item.source_to_board
    role: FabHoleRole = "via" if isinstance(item.source_object, AltiumPcbVia) else "pad"
    # The drill's ends from the hole as stated: its placement's offset in
    # whole nanometres, rounded once.
    stated = stated_placement(placement)
    drill = hole_drill(item.geometry, placement if stated is UNSET else stated)
    drilled = item.pair != "backdrill"
    tolerance = _saved_tolerance(item.source_object) if drilled else None
    protection = _via_protection(item.source_object) if drilled else None
    cavity = (
        slot_cavity(item.source_object, _frame_offset(item.geometry))
        if chords and isinstance(item.source_object, AltiumPcbPad)
        else None
    )
    return FabHole(
        id=hole_id(item.id),
        shape=item.geometry,
        placement=stated,
        plated=item.plated,
        drill_pair=pair,
        role="backdrill" if item.pair == "backdrill" else role,
        drill=given(drill),
        net=given(net_name(item.net)),
        source=ids.source(item.source_object, copy),
        copy=given(copy),
        tolerance=given(tolerance),
        cavity=given(cavity),
        via_protection=given(protection),
    )


# The contract's IPC-4761 types by the saved type (``PcbIpc4761ViaType``).
_VIA_PROTECTION_TYPES: dict[int, FabViaProtectionType] = {
    1: "type_1a",
    2: "type_1b",
    3: "type_2a",
    4: "type_2b",
    5: "type_3a",
    6: "type_3b",
    7: "type_4a",
    8: "type_4b",
    9: "type_5",
    10: "type_6a",
    11: "type_6b",
    12: "type_7",
}


def _via_protection(record: object) -> FabViaProtection | None:
    """A via's IPC-4761 protection: its type as the via-structure side table
    saves it; none for a pad, a via that saves no type, or a type the
    contract does not name (Rust ``BoardRecords::via_protection``)."""

    if not isinstance(record, AltiumPcbVia):
        return None
    found = _VIA_PROTECTION_TYPES.get(int(record.ipc4761_via_type))
    return None if found is None else FabViaProtection(type=found)


def _frame_offset(shape: object) -> tuple[int, int]:
    """Where a hole's frame puts its centre: a disk is stated at its centre
    in the board's frame, every other hole about its frame's origin."""

    if isinstance(shape, GeomDisk2D):
        return (shape.center.x, shape.center.y)
    return (0, 0)


# Altium's mark of a hole tolerance it saves none of (Not Applicable).
_TOLERANCE_UNSET = 0x7FFFFFFF


def _saved_tolerance(record: object) -> FabTolerance | None:
    """A pad's or via's hole tolerances as saved, in whole nanometres, as
    Altium's IPC-2581 writes them (``plusTol``, ``minusTol``); none where it
    saves neither, or both as 0, which IPC-2581 writes as 0."""

    plus = int(getattr(record, "hole_positive_tolerance", _TOLERANCE_UNSET))
    minus = int(getattr(record, "hole_negative_tolerance", _TOLERANCE_UNSET))
    plus_nm = 0 if plus == _TOLERANCE_UNSET else pcb_internal_to_nm(plus)
    minus_nm = 0 if minus == _TOLERANCE_UNSET else pcb_internal_to_nm(minus)
    # LengthNm holds no negative length; a negative saved tolerance states none.
    if (plus_nm == 0 and minus_nm == 0) or plus_nm < 0 or minus_nm < 0:
        return None
    return FabTolerance(minus=minus_nm, plus=plus_nm)


def _within(entries: list[HoleEntry]) -> list[HoleEntry]:
    """Each stated hole that lies within another of its board and drill
    span (``holes_within_holes``) names the hole it lies within."""

    placed: list[PlacedHole] = []
    indices: list[int] = []
    for index, entry in enumerate(entries):
        hole = entry.item
        if hole is None:
            continue
        transform = (
            hole.placement
            if isinstance(hole.placement, GeomAffine2D)
            else GeomAffine2D.identity()
        )
        try:
            shape = shape_from_geometry(hole.shape, transform)
        except PlacedShapeError:
            continue
        drawn = entry.drawn
        placed.append(
            PlacedHole(
                hole.net if isinstance(hole.net, str) else None,
                hole.id,
                None,
                hole.plated,
                entry.span,
                shape,
                drawn.pair,
                (drawn.span[0].token, drawn.span[1].token),
                hole.copy if isinstance(hole.copy, str) else None,
            )
        )
        indices.append(index)
    found = list(entries)
    for inner, host in holes_within_holes(placed).items():
        entry, hosting = found[indices[inner]], found[indices[host]]
        assert entry.item is not None and hosting.item is not None
        found[indices[inner]] = HoleEntry(
            entry.drawn,
            _replaced(entry.item, within=hosting.item.id),
            None,
            entry.span,
        )
    return found


def _replaced(hole: FabHole, **changes: object) -> FabHole:
    import msgspec

    return msgspec.structs.replace(hole, **changes)


@dataclass(frozen=True, slots=True)
class CounterholeEntry:
    """One drawn counterhole, its item (None where no drill pair holds its
    span) and its span's names."""

    drawn: DrawnCounterhole
    item: FabCounterhole | None
    span: tuple[str, str]


@dataclass(frozen=True, slots=True)
class CounterholesPart:
    items: tuple[FabCounterhole, ...]
    entries: tuple[CounterholeEntry, ...]
    diagnostics: tuple[PcbFabDiagnostic, ...]

    def notes(self) -> list[PcbFabDiagnostic]:
        """Each counterhole the view leaves out (no drill pair holds its
        span), in draw order, as the error ``item_not_stated``."""

        return [
            _left_out(entry.drawn, "no drill pair holds its span")
            for entry in self.entries
            if entry.item is None
        ]


def counterholes_part(view: FabView) -> CounterholesPart:
    """Every counterbore and countersink in pad order, top before bottom,
    with the drill pair of its span (a regular pair's before another's)."""

    draw = view._draw
    counterholes = draw._counterholes()
    ids = source_ids(draw)
    names = view._part("layer_names", layer_names)
    pairs: dict[tuple[str, str], int] = {}
    for pair in sorted(draw._drill_pairs(), key=lambda item: item.kind != "regular"):
        pairs.setdefault(span_key(pair.span[0].token, pair.span[1].token), pair.number)
    entries: list[CounterholeEntry] = []
    for counterhole in counterholes.items:
        keys = (counterhole.span[0].token, counterhole.span[1].token)
        span = (names.get(keys[0], keys[0]), names.get(keys[1], keys[1]))
        pair = pairs.get(span_key(*keys))
        item = None if pair is None else _counterhole(counterhole, pair, keys, ids)
        entries.append(CounterholeEntry(counterhole, item, span))
    items = tuple(entry.item for entry in entries if entry.item is not None)
    return CounterholesPart(items, tuple(entries), counterholes.diagnostics)


def _counterhole(
    item: DrawnCounterhole, pair: int, keys: tuple[str, str], ids: SourceIds
) -> FabCounterhole:
    copy = getattr(item, "board_copy", None)
    return FabCounterhole(
        id=item.id,
        net=given(net_name(item.net)),
        source=ids.source(item.source_object, copy),
        copy=given(copy),
        center=coordinate_nm(item.center),
        diameter=round_nm(item.diameter_nm),
        depth=round_nm(item.depth_nm),
        angle=round_nm(math.degrees(item.angle) * 1000.0),
        kind=item.kind,
        side=item.side,
        plated=item.plated,
        drill_pair=pair,
        span_keys=keys,
    )


@dataclass(frozen=True, slots=True)
class ProfilePart:
    profile: FabProfile | None
    diagnostics: tuple[PcbFabDiagnostic, ...]


def profile_part(view: FabView) -> ProfilePart:
    """The board's outline as saved, its cutouts on the outline or outside
    the board as the view's ``edge_cutouts`` states them (``edge_cutouts``);
    none without an outer ring."""

    from altium_monkey.fab.view.edge_cutouts import stated_cutouts

    draw = view._draw
    product = draw._profile()
    if product.outer is None:
        return ProfilePart(None, product.diagnostics)
    ids = source_ids(draw)
    stated = stated_cutouts(
        product.outer.geometry,
        [(cutout.geometry, cutout.source_object) for cutout in product.cutouts],
        view._context.edge_cutouts,
    )
    cutouts = tuple(
        FabCutout(
            ring=ring,
            source=ids.source(source, None) if source is not None else UNSET,
        )
        for ring, source in zip(stated.cutouts, stated.sources, strict=True)
    )
    return ProfilePart(
        FabProfile(outer=stated.outer, cutouts=cutouts),
        (*product.diagnostics, *stated.notes),
    )


@dataclass(frozen=True, slots=True)
class ChildStep:
    """A child board the copies place: its step id here, its path, its file
    and its own view (None for a child the draw does not hold)."""

    step: str
    path: Path
    file: FabFileIdentity
    view: PcbFabView | None


def step_ids(draw: PcbFabView) -> dict[Path, str]:
    """Each distinct child board of a panel's tree, by its file, as its
    step: ``s1`` and on, breadth first, each board once at its first copy,
    so the boards a nested panel's copies place have steps of their own."""

    found: dict[Path, str] = {}
    level = [draw]
    while level:
        below: list[PcbFabView] = []
        for parent in level:
            for occurrence, _ in board_copy_profiles(parent):
                path = occurrence.child_path
                if path in found:
                    continue
                found[path] = f"s{len(found) + 1}"
                child = child_board_view(parent, occurrence)
                if child is not None:
                    below.append(child)
        level = below
    return found


@dataclass(frozen=True, slots=True)
class RepeatsPart:
    """The copies stated as repeats, each distinct child board's step in
    the order its copies first appear, and the copies' notes."""

    repeats: tuple[FabRepeat, ...]
    children: tuple[ChildStep, ...]
    diagnostics: tuple[PcbFabDiagnostic, ...]


def repeats_part(view: FabView) -> RepeatsPart:
    """Each copy of a child board as a repeat of the child's step (``s1``
    and on, one per distinct child), placed, its outline placed with it. A
    copy with no outline, or placed by no rigid motion, is no repeat. Its
    notes: flattened, what the panel's arrays say of the copies drawn into
    it (a viewport left out, an array of no copies, a missing child, one
    holding arrays of its own), as Rust's composition states them at board
    scope; then each copy's. Under steps each child step answers its own."""

    draw = view._composed()
    records = array_records(draw._pcbdoc)
    children: dict[Path, ChildStep] = {}
    repeats: list[FabRepeat] = []
    flattened = view._context.copies == "flatten"
    notes: list[PcbFabDiagnostic] = (
        list(board_occurrences(draw).diagnostics) if flattened else []
    )
    for occurrence, profile in board_copy_profiles(draw):
        path = occurrence.child_path
        if path not in children:
            children[path] = _child_step(draw, occurrence, view._step_id(path))
        name = f"Copy {occurrence.id} of {path.name}"
        outline = (
            None
            if profile.outer is None
            else place_ring(profile.outer.geometry, occurrence.to_panel)
        )
        notes.extend(_copy_notes(occurrence, name, profile, outline))
        if outline is None:
            continue
        transmitted = _transmitted_keys(view, children[path], occurrence)
        repeats.append(
            FabRepeat(
                id=occurrence.id,
                step=children[path].step,
                placement=occurrence.to_panel,
                outline=outline,
                array=records.get(occurrence.record_index, UNSET),
                flattened=flattened,
                layers=transmitted if transmitted is not None else UNSET,
            )
        )
    return RepeatsPart(tuple(repeats), tuple(children.values()), tuple(notes))


def _transmitted_keys(
    view: FabView, child: ChildStep, occurrence: PcbBoardOccurrence
) -> tuple[str, ...] | None:
    """The child step's keys a copy transmits, in the matrix order of the
    child's own content, where its array's ``TRANSMITLAYERS`` leaves one
    out: each key but those whose layer (the key's own, else its ``base``)
    is left out. None where the copy transmits every key."""

    if not occurrence.untransmitted_layers or child.view is None:
        return None
    from altium_monkey.fab.view.draw_stage import child_draw_options, draw_stage
    from altium_monkey.fab.view.queries import fab_view

    own = draw_stage(
        child.view._pcbdoc,
        child_draw_options(
            view._composed(),
            project_parameters=child.view._project_parameters_raw,
        ),
        compose_embedded_boards=False,
    )
    child_view = fab_view(own, view._context, child.step, view._tree_steps())
    real = child_view._real_layers()
    kept: list[str] = []
    rows = child_view.layers()
    for row in rows:
        layer = real.get(row.key) or (
            real.get(row.base) if isinstance(row.base, str) else None
        )
        if layer is None or (
            layer.ref.v7_saved_layer_id not in occurrence.untransmitted_layers
        ):
            kept.append(row.key)
    return tuple(kept) if len(kept) < len(rows) else None


def _child_step(
    draw: PcbFabView, occurrence: PcbBoardOccurrence, step: str
) -> ChildStep:
    path = occurrence.child_path
    return ChildStep(
        step,
        path,
        FabFileIdentity(file_name=path.name, sha256=occurrence.child_sha256),
        child_board_view(draw, occurrence),
    )


def _copy_notes(
    occurrence: PcbBoardOccurrence,
    name: str,
    profile: object,
    outline: object | None,
) -> list[PcbFabDiagnostic]:
    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic

    if getattr(profile, "outer", None) is None:
        return [
            PcbFabDiagnostic(
                "embedded_board_copy_without_outline",
                "warning",
                f"{name} has no outer outline: its board-edge rout is not written",
                board_copy=occurrence.id,
            )
        ]
    if outline is None:
        return [
            PcbFabDiagnostic(
                ITEM_NOT_STATED,
                "error",
                f"{name} is not stated in the Fab view: its placement is "
                "not a rigid motion",
                board_copy=occurrence.id,
            )
        ]
    cutouts: Sequence[object] = getattr(profile, "cutouts", ())
    if not cutouts:
        return []
    return [
        PcbFabDiagnostic(
            "embedded_board_copy_cutouts_not_routed",
            "warning",
            f"{name}: the child board's {len(cutouts)} cutouts are "
            "not routed (no Altium reference of a panel rout shows them)",
            board_copy=occurrence.id,
        )
    ]


def array_records(document: AltiumPcbDoc) -> dict[int, FabRepeatArray]:
    """Each embedded board array record's rows, columns and pitches."""

    from altium_monkey.altium_pcb_embedded_board import interpret_embedded_boards

    found: dict[int, FabRepeatArray] = {}
    for source in interpret_embedded_boards(document.embedded_boards):
        rows, columns = source.rows, source.columns
        row_pitch, column_pitch = source.row_pitch, source.column_pitch
        if None in (rows, columns, row_pitch, column_pitch):
            continue
        rows, columns = cast(int, rows), cast(int, columns)
        row_nm = int(pcb_internal_to_nm(cast(int, row_pitch)))
        column_nm = int(pcb_internal_to_nm(cast(int, column_pitch)))
        if rows < 1 or columns < 1 or row_nm < 0 or column_nm < 0:
            continue
        found[source.record_index] = FabRepeatArray(
            rows=rows, columns=columns, row_pitch=row_nm, column_pitch=column_nm
        )
    return found


@dataclass(frozen=True, slots=True)
class BoardPart:
    board: FabBoard
    diagnostics: tuple[PcbFabDiagnostic, ...]


def board_part(document: AltiumPcbDoc, step: str = FIRST_STEP) -> BoardPart:
    """A board's step: its id (``s0``, or a child's own), its file's stem,
    name and SHA-256, and its user origin (Source zero, with a warning,
    where it saves none that is a finite number)."""

    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic

    origin = finite_origin(document)
    notes: tuple[PcbFabDiagnostic, ...] = ()
    if origin is None:
        origin = Coordinate2D(x=0, y=0)
        notes = (
            PcbFabDiagnostic(
                USER_ORIGIN_UNAVAILABLE,
                "warning",
                "the board's user origin is not a finite number: the step's "
                "origin is Source zero",
                None,
                None,
            ),
        )
    path = document.filepath
    board = FabBoard(
        step=step,
        name=path.stem if path is not None else "",
        file=FabFileIdentity(
            file_name=path.name if path is not None else "",
            sha256=_read_sha256(document),
        ),
        origin=origin,
    )
    return BoardPart(board, notes)


def footprint_board_part(name: str, step: str = FIRST_STEP) -> BoardPart:
    """A library footprint's step: named by the footprint, at its own
    origin (0, 0), the frame its primitives are saved in. It is read from no
    board file, so its file is no file's: no name, the SHA-256 of no
    bytes."""

    board = FabBoard(
        step=step,
        name=name,
        file=FabFileIdentity(file_name="", sha256=hashlib.sha256(b"").hexdigest()),
        origin=Coordinate2D(x=0, y=0),
    )
    return BoardPart(board, ())


def _read_sha256(document: AltiumPcbDoc) -> str:
    """The SHA-256 of the bytes a board was read from: a view answers from
    the board as it was read, whatever its file holds now. A board read from
    no bytes states its file's, else no bytes'."""

    source = getattr(document, "_source_bytes", None)
    if isinstance(source, bytes):
        known = getattr(document, "_source_bytes_sha256", None)
        return known if isinstance(known, str) else hashlib.sha256(source).hexdigest()
    path = document.filepath
    data = path.read_bytes() if path is not None and path.is_file() else b""
    return hashlib.sha256(data).hexdigest()


def drill_pairs(view: FabView) -> tuple[FabDrillPair, ...]:
    """The board's drill pairs (``PcbFabView._drill_pairs``): each one's
    number, kind and end layers by name and key."""

    return tuple(
        FabDrillPair(
            id=pair.number,
            kind=pair.kind,
            span=pair.names,
            span_keys=(pair.span[0].token, pair.span[1].token),
        )
        for pair in view._draw._drill_pairs()
    )


def _raw_origin_axis_is_finite(raw_record: Mapping[str, object], key: str) -> bool:
    """Return False when a saved Board6 origin axis is a non-finite number."""

    raw_value: object = None
    for candidate_key, value in raw_record.items():
        if str(candidate_key).upper() == key:
            raw_value = value
            break
    if raw_value is None:
        return True
    token = str(raw_value).strip(" \t\r\n\x00")
    lower = token.lower()
    for suffix in ("mil", "mm", "um", "m"):
        if lower.endswith(suffix):
            token = token[: -len(suffix)].strip()
            break
    try:
        parsed = float(token)
    except ValueError:
        return True
    return math.isfinite(parsed)


def finite_origin(document: AltiumPcbDoc) -> Coordinate2D | None:
    """The board's user origin in nanometres (Board6 ``ORIGINX``,
    ``ORIGINY``, read in mils); Source zero for a board with no Board6
    record, and None for an origin that is not a finite number."""

    board = document.board
    if board is None:
        return Coordinate2D(x=0, y=0)
    raw_record = board.raw_record or {}
    if not (
        _raw_origin_axis_is_finite(raw_record, "ORIGINX")
        and _raw_origin_axis_is_finite(raw_record, "ORIGINY")
    ):
        return None
    x, y = float(board.origin_x), float(board.origin_y)
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    return Coordinate2D(
        x=pcb_mils_to_nm(board.origin_x), y=pcb_mils_to_nm(board.origin_y)
    )


__all__ = [
    "FIRST_STEP",
    "BoardPart",
    "ChildStep",
    "CounterholeEntry",
    "CounterholesPart",
    "HoleEntry",
    "HolesPart",
    "ProfilePart",
    "RepeatsPart",
    "array_records",
    "SOURCE_VALUE_DEFAULTED",
    "FontsPart",
    "board_part",
    "counterholes_part",
    "drill_pairs",
    "font_json",
    "fonts_part",
    "source_value_notes",
    "finite_origin",
    "hole_drill",
    "hole_id",
    "holes_part",
    "layer_names",
    "profile_part",
    "repeats_part",
]


@dataclass(frozen=True, slots=True)
class FontsPart:
    """The board's font report (no entries where no Text uses a font) and
    its font diagnostics."""

    report: FabFontReport
    diagnostics: tuple[PcbFabDiagnostic, ...]
    # The report as its JSON states it, each first Text's source a
    # collection and index (the view's source form).
    saved: dict[str, object] | None = None


def fonts_part(view: FabView) -> FontsPart:
    """The fonts the board's Texts use (``PcbFabView._font_report``), their
    unknowns left out and each first Text's location in whole nanometres."""

    from msgspec import convert

    draw = view._draw
    report = draw._font_report()
    notes = tuple(draw._font_diagnostics())
    saved = font_json(report.to_json())
    stated = convert(_named_sources(saved), FabFontReport)
    return FontsPart(stated, notes, saved if stated.entries else None)


def _named_sources(data: dict[str, object]) -> dict[str, object]:
    """The report with each first Text's source as its id (``text.7``)."""

    entries: list[object] = []
    for entry in cast("list[dict[str, object]]", data["entries"]):
        first = entry.get("first_source")
        if isinstance(first, dict):
            source = first.get("source")
            if isinstance(source, list | tuple) and len(source) == 2:
                first = {**first, "source": f"{source[0]}.{source[1]}"}
            entry = {**entry, "first_source": first}
        entries.append(entry)
    return {**data, "entries": entries}


def font_json(data: Mapping[str, object]) -> dict[str, object]:
    """The font report's JSON with its unknowns left out and the first
    Text's location in whole nanometres."""

    entries: list[dict[str, object]] = []
    for entry in cast("list[dict[str, object]]", data.get("entries", [])):
        kept = {key: value for key, value in entry.items() if value is not None}
        first = kept.get("first_source")
        if isinstance(first, dict):
            first = {key: value for key, value in first.items() if value is not None}
            location = first.get("location")
            if isinstance(location, list | tuple) and len(location) == 2:
                first["location"] = {
                    "x": round_nm(location[0]),
                    "y": round_nm(location[1]),
                }
            kept["first_source"] = first
        entries.append(kept)
    return {**data, "entries": entries}


def source_value_notes(view: FabView) -> tuple[PcbFabDiagnostic, ...]:
    """A ``source_value_defaulted`` warning for each pad, pad corner record
    and component body saving a value outside its native domain
    (``source_values``), as Rust's document reader reports them; a body's
    names no source, as Rust's names none."""

    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic
    from altium_monkey.fab.view.source_values import (
        body_value_fault,
        corner_entry_fault,
        defaulted_message,
        pad_value_fault,
    )

    document = view._draw._pcbdoc
    pads = list(getattr(document, "pads", ()) or ())
    faults: list[tuple[object | None, str | None]] = [
        (pad, pad_value_fault(pad)) for pad in pads
    ]
    for record in getattr(document, "corner_radius_chamfer", ()) or ():
        index = getattr(record, "primitive_index", None)
        if isinstance(index, int) and 0 <= index < len(pads):
            faults.append((pads[index], corner_entry_fault(record)))
    faults.extend(
        (None, body_value_fault(body))
        for family in ("component_bodies", "shapebased_component_bodies")
        for body in getattr(document, family, ()) or ()
    )
    return tuple(
        PcbFabDiagnostic(
            SOURCE_VALUE_DEFAULTED, "warning", defaulted_message(fault), None, record
        )
        for record, fault in faults
        if fault is not None
    )


SOURCE_VALUE_DEFAULTED = "source_value_defaulted"
