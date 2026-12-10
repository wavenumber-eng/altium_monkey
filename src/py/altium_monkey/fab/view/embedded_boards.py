"""Embedded board arrays in the Fab view: each array's child board at every step.

Altium's fabrication outputs draw an embedded board array's child board at
every step of the array, one level deep, and leave viewports out. This module
finds each array's child board as Altium finds it, enumerates the array's
occurrences, and places the child's own drawn items into what the panel's
draw methods draw.

Altium Designer 26.10.1.6 captures are the evidence:

- Placement, row-major steps, rotation and both origin modes. Altium drills
  every child hole where this transform puts it, within 0.1 mil.
- A mirrored array flips its child board. Top and bottom layers swap fully,
  and the step indices run backwards.
- ``TRANSMITLAYERS`` leaves the listed child layers out.
- Gerber and NC drill draw one level of embedded boards: a child board's own
  arrays are not drawn (AOD-043).
- Every track end of the child's mechanical layers lies on the panel's GM
  files at every copy, and the copies, mirrored, swap the child's MECHPAIR
  layer pairs (Mechanical 2 and 15, 9 and 13) while Mechanical 1 and 32 stay.
- With a child board missing, Altium writes no panel outputs. The Fab view
  draws the panel and every child board it can read, with an error per
  array whose child is missing (AOD-040, ``MISSING_CHILD_SEVERITY``).

The board profile stays the panel's own, and so does its output layer list.
A composed draw method (``composes_embedded_boards``) draws the board's own
content, then adds the copies' of the same draw of each child; a panel keeps
each composed draw. A child board is drawn once for its copies and its own
view: both read the child's draw stage (``draw_stage``), the copies its own
draws.
"""

from __future__ import annotations

import hashlib
import inspect
import math
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from copy import copy
from dataclasses import dataclass, replace
from functools import wraps
from pathlib import Path, PureWindowsPath
from typing import (
    TYPE_CHECKING,
    Concatenate,
    Literal,
    ParamSpec,
    Protocol,
    TypeVar,
    cast,
)

from altium_monkey.altium_pcb_embedded_board import (
    PcbEmbeddedBoardDiagnosticSeverity,
    PcbEmbeddedBoardKind,
    PcbEmbeddedBoardSource,
    interpret_embedded_boards,
)
from altium_monkey.altium_pcb_embedded_board_authoring import (
    child_anchor,
    child_outline_points,
)
from altium_monkey.altium_pcb_layer_ref import (
    PcbLayerFamily,
    PcbLayerRef,
    coerce_pcb_layer_ref,
)
from altium_monkey.altium_pcb_enums import PcbLayer
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.altium_record_pcb__net import AltiumPcbNet
from altium_monkey.altium_pcb_layer_context import PcbLayerFace
from altium_monkey.fab.view.normalize import stated_stroke, whole_offset
from altium_monkey.fab.view.output_layers import UNREGISTERED_MECHANICAL
from altium_monkey.fab.view.surface_films import (
    face_groups,
    face_layer_id,
    surface_film_face,
)
from altium_monkey.geom.generated import GeomAffine2D

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

    from altium_monkey.fab.view.pcb_fab_view import (
        Drawn,
        PcbFabDiagnostic,
        PcbFabView,
        PcbProfile,
    )

Severity = Literal["info", "warning", "error"]

# AOD-040. With a child board missing, Altium writes no panel outputs at all;
# Altium's captures record its error dialogs. The Fab view never stops instead.
# It composes every child board that resolves and gives one diagnostic of this
# severity per array whose child is missing, naming the record and the path.
# The severity is set here and used by ``_missing_child`` only.
MISSING_CHILD_SEVERITY: Severity = "error"

CHILD_MISSING = "embedded_board_child_missing"
CYCLE = "embedded_board_cycle"
VIEWPORT = "embedded_board_viewport"
EMPTY_ARRAY = "embedded_board_empty_array"
NESTED_NOT_DRAWN = "embedded_board_nested_not_drawn"
LAYER_NOT_TRANSMITTED = "embedded_board_layer_not_transmitted"
CHILD_LAYER_ABSENT = "embedded_board_child_layer_absent"
CHILD_SPAN_ABSENT = "embedded_board_child_span_absent"
FLIP_INNER_UNCONFIRMED = "embedded_board_flip_inner_layers_unconfirmed"
PLANE_UNCONFIRMED = "embedded_board_plane_unconfirmed"

_MECHPAIR_KEY = re.compile(r"MECHPAIR(\d+)L([12])", re.IGNORECASE)

# Nanometres per Altium internal unit (1e-4 mil).
_NM_PER_UNIT_NUMERATOR = 254
_NM_PER_UNIT_DENOMINATOR = 100

# Layers a flipped child board swaps besides its copper, which reverses.
_SIDE_PAIRS = (
    ("TOPOVERLAY", "BOTTOMOVERLAY"),
    ("TOPSOLDER", "BOTTOMSOLDER"),
    ("TOPPASTE", "BOTTOMPASTE"),
)


@dataclass(frozen=True)
class PcbBoardOccurrence:
    """One step of an embedded board array: one copy of its child board.

    ``id`` is ``e<record index>[<row>,<column>]``. Rows and columns count in
    the array's own order; ``step_row`` and ``step_column`` are the steps the
    copy takes, reversed when the array is mirrored. ``anchor`` is the child
    point that lands on the array's X, Y (internal units, child frame).
    ``to_panel`` maps the child's board nanometres to the panel's. A flipped
    copy shows the child's bottom side up. ``untransmitted_layers`` are the V7
    layer ids of the child layers ``TRANSMITLAYERS`` leaves out.
    """

    id: str
    record_index: int
    row: int
    column: int
    step_row: int
    step_column: int
    child_path: Path
    child_sha256: str
    anchor: tuple[int, int]
    to_panel: GeomAffine2D
    flipped: bool
    untransmitted_layers: frozenset[int]


@dataclass(frozen=True)
class PcbBoardOccurrences:
    """A panel's board occurrences, and what its arrays leave out or miss."""

    occurrences: tuple[PcbBoardOccurrence, ...] = ()
    diagnostics: tuple[PcbFabDiagnostic, ...] = ()


def board_occurrences(view: PcbFabView) -> PcbBoardOccurrences:
    """Every board occurrence of the view's embedded board arrays."""

    composition = _composition(view)
    if composition is None:
        return PcbBoardOccurrences()
    return composition.occurrences()


def embedded_mechanical_numbers(view: PcbFabView) -> frozenset[int]:
    """The mechanical layers the view's embedded boards enable on the panel.

    Altium's panel Gerber writes the child boards' enabled mechanical layers.
    """

    composition = _composition(view)
    if composition is None:
        return frozenset()
    return composition.mechanical_numbers()


def board_copy_profiles(
    view: PcbFabView,
) -> tuple[tuple[PcbBoardOccurrence, PcbProfile], ...]:
    """Each board occurrence with its child board's own profile, in the
    child's frame, in occurrence order (record order, then row-major).

    The board profile stays the panel's own; Altium's board-edge rout also
    routs each copy's outline after the panel's.
    """

    composition = _composition(view)
    if composition is None:
        return ()
    return composition.copy_profiles()


def embedded_film_faces(
    view: PcbFabView, face: PcbLayerFace
) -> tuple[tuple[int, PcbLayerRef], ...]:
    """The face layers (``face_layer_id``, ref) of every child board's used
    substacks, one level deep, which the panel's mask and paste films group
    with its own.

    Altium's Gerber writer collects the substacks the films group: the board's
    primary one and each board region's, then each embedded board's board's,
    each once. A panel whose own regions follow one substack, its child's flex
    substack facing Layer 1 and Layer 2, has ``.GTS1``, ``.GBS1``, ``.GTP1``
    and ``.GBP1`` holding the child's flex openings."""

    composition = _composition(view)
    if composition is None:
        return ()
    return composition.film_faces(face)


def child_board_view(
    view: PcbFabView, occurrence: PcbBoardOccurrence
) -> PcbFabView | None:
    """The occurrence's child board as a board of its own, or None when the
    view does not hold that child.

    Its products are the child's items with the child's own arrays composed
    one level, as the view composes the panel's: what a step-and-repeat
    output writes once per board and repeats at every copy. Altium's IPC-2581
    writes a ``Step`` per distinct board, each with its own
    ``StepRepeat`` rows, so every level of nesting is kept
    (Altium's exporter lists every board, then each board's step repeats).
    """

    composition = _composition(view)
    if composition is None:
        return None
    return composition.board_view(occurrence.child_path)


def child_board_candidates(
    panel_path: Path | None, document_path: str
) -> tuple[Path, ...]:
    """Where Altium looks for an array's child board, in order.

    Beside the panel file first, then the stored path when it is absolute.
    Altium stores Windows paths.
    """

    stored = PureWindowsPath(document_path)
    if not stored.name:
        return ()
    candidates: list[Path] = []
    if panel_path is not None:
        beside = Path(stored.name) if stored.is_absolute() else Path(*stored.parts)
        candidates.append(panel_path.parent / beside)
    if stored.is_absolute():
        candidates.append(Path(document_path))
    return tuple(candidates)


def occurrence_transform(
    source: PcbEmbeddedBoardSource,
    anchor: tuple[int, int],
    step_row: int,
    step_column: int,
) -> GeomAffine2D | None:
    """The child-to-panel affine of one step, in board nanometres, or None
    when the record's placement fields do not read.

    ``p_panel = (X, Y) + R(rotation) * M^mirror * (p_child - anchor + step)``
    with ``M = diag(-1, 1)`` and ``step = (column pitch * step column, row
    pitch * step row)``. Multiples of 90 degrees rotate exactly.
    """

    placement = _placement(source)
    if placement is None:
        return None
    return _transform(placement, anchor, step_row, step_column)


def _transform(
    placement: _Placement, anchor: tuple[int, int], step_row: int, step_column: int
) -> GeomAffine2D:
    cosine, sine = _rotation(placement.rotation_degrees)
    sign = -1.0 if placement.mirror else 1.0
    a, b, c, d = cosine * sign, sine * sign, -sine, cosine
    local_x = _nm(placement.column_pitch * step_column - anchor[0])
    local_y = _nm(placement.row_pitch * step_row - anchor[1])
    return GeomAffine2D(
        a,
        b,
        c,
        d,
        _nm(placement.x) + a * local_x + c * local_y,
        _nm(placement.y) + b * local_x + d * local_y,
    )


_P = ParamSpec("_P")
_T = TypeVar("_T")
_V = TypeVar("_V", bound="PcbFabView")


def composes_embedded_boards(
    method: Callable[Concatenate[_V, _P], Drawn[_T]],
) -> Callable[Concatenate[_V, _P], Drawn[_T]]:
    """Add each board occurrence's child items to what ``method`` draws.

    The child's is the same draw of the child's draw stage, on the child
    layer the panel layer maps to (``method``'s first argument; none for the
    holes), without the child's own arrays: Altium's outputs draw one level
    of embedded boards (AOD-043). A panel keeps each composed draw by the
    call's arguments (the film included, which picks the child's film). A
    board with no arrays draws its own.
    """

    takes_film = "film" in inspect.signature(method).parameters

    @wraps(method)
    def composed(view: _V, /, *args: _P.args, **kwargs: _P.kwargs) -> Drawn[_T]:
        composition = _composition(view)
        if composition is None:
            return method(view, *args, **kwargs)
        key = _call_key(method.__name__, args, kwargs)
        found = composition.composed.get(key) if key is not None else None
        if found is not None:
            return cast("Drawn[_T]", found)
        own = method(view, *args, **kwargs)
        layer_ref = args[0] if args and isinstance(args[0], PcbLayerRef) else None

        def fetch(child: PcbFabView, child_ref: PcbLayerRef | None) -> object | None:
            keywords = _child_keywords(kwargs)
            if takes_film and layer_ref is not None and child_ref is not None:
                film = _child_film(
                    view, child, layer_ref, child_ref, kwargs.get("film", 0)
                )
                if film is _NO_FILM:
                    return None
                keywords["film"] = film
            return cast("Callable[..., object]", method)(
                child, *_child_arguments(args, child_ref), **keywords
            )

        drawn = cast("Drawn[_T]", composition.compose(own, layer_ref, fetch))
        if key is not None:
            composition.composed[key] = drawn
        return drawn

    return composed


def _call_key(
    name: str, args: tuple[object, ...], kwargs: Mapping[str, object]
) -> tuple[object, ...] | None:
    """A composed draw's key: the method and its arguments; None for
    arguments that cannot key it."""

    key = (name, args, tuple(sorted(kwargs.items())))
    try:
        hash(key)
    except TypeError:
        return None
    return key


# A panel film no film of a child board's matches: the child draws nothing.
_NO_FILM = object()


def _child_film(
    view: PcbFabView,
    child: PcbFabView,
    panel_ref: PcbLayerRef,
    child_ref: PcbLayerRef,
    film: object,
) -> object:
    """The child's film that a panel film draws: the one facing the panel
    film's layer (``face_layer_id``), as Altium groups a child's substacks
    with the panel's (``embedded_film_faces``); None (every film) for None,
    ``_NO_FILM`` when the child has no substack facing it."""

    if film is None:
        return None
    films = view._surface_films(panel_ref)
    if not films:
        return film
    if not isinstance(film, int) or film >= len(films):
        return _NO_FILM
    wanted = face_layer_id(films[film].face_ref)
    own = child._surface_films(child_ref)
    if own:
        return next(
            (item.number for item in own if face_layer_id(item.face_ref) == wanted),
            _NO_FILM,
        )
    face = surface_film_face(child_ref)
    groups = {} if face is None else face_groups(child._pcbdoc.layers(), face)
    if not groups:
        return 0 if film == 0 else _NO_FILM
    return 0 if wanted in groups else _NO_FILM


def composes_embedded_graphics(
    method: Callable[Concatenate[_V, _P], Drawn[_T]],
) -> Callable[Concatenate[_V, _P], Drawn[_T]]:
    """Add each copy's child artwork to the mechanical and Keep-Out layer
    artwork ``method`` draws.

    Altium's panel Gerber draws the child boards' mechanical and Keep-Out
    layers at every copy. Overlays come through ``legend_layer``, which
    composes them already.
    """

    @wraps(method)
    def composed(view: _V, /, *args: _P.args, **kwargs: _P.kwargs) -> Drawn[_T]:
        drawn = method(view, *args, **kwargs)
        composition = _composition(view)
        layer_ref = args[0] if args else None
        if (
            composition is None
            or not isinstance(layer_ref, PcbLayerRef)
            or not _composed_graphic_layer(layer_ref)
        ):
            return drawn

        def fetch(child: PcbFabView, child_ref: PcbLayerRef | None) -> object:
            return cast("Callable[..., object]", method)(
                child, *_child_arguments(args, child_ref), **_child_keywords(kwargs)
            )

        return cast("Drawn[_T]", composition.compose_graphics(drawn, layer_ref, fetch))

    return composed


def _composed_graphic_layer(layer_ref: PcbLayerRef) -> bool:
    """Whether a panel's graphic layer shows its child boards' artwork: a
    mechanical layer, or the Keep-Out layer."""

    return (
        layer_ref.family is PcbLayerFamily.MECHANICAL
        or layer_ref.legacy_layer is PcbLayer.KEEPOUT
    )


@dataclass(frozen=True)
class _Placement:
    """An array's readable placement fields."""

    x: int
    y: int
    rotation_degrees: float
    mirror: bool
    rows: int
    columns: int
    row_pitch: int
    column_pitch: int
    origin_mode: int


@dataclass(frozen=True)
class _Note:
    """A record-level diagnostic before it is filed in a product."""

    code: str
    severity: Severity
    message: str
    record: object | None


@dataclass
class _Child:
    """One distinct child board, read once for all its occurrences."""

    path: Path
    sha256: str
    view: PcbFabView
    refs: dict[str, PcbLayerRef]
    flip: dict[str, str]
    arrays: int

    def layer(self, panel_token: str, flipped: bool) -> PcbLayerRef | None:
        """The child layer a panel layer shows in a copy."""

        return self.refs.get(
            self.flip.get(panel_token, panel_token) if flipped else panel_token
        )

    def panel_token(self, child_token: str, flipped: bool) -> str:
        """The panel layer a child layer lands on in a copy."""

        return self.flip.get(child_token, child_token) if flipped else child_token

    def mechanical(self, layer_ref: PcbLayerRef, flipped: bool) -> PcbLayerRef:
        """The child mechanical layer a panel mechanical layer shows."""

        token = self.panel_token(layer_ref.token, flipped)
        return layer_ref if token == layer_ref.token else coerce_pcb_layer_ref(token)


class _Item(Protocol):
    @property
    def id(self) -> str: ...

    @property
    def ordinal(self) -> int: ...

    @property
    def source_to_board(self) -> GeomAffine2D: ...

    @property
    def net(self) -> object | None: ...

    @property
    def board_copy(self) -> str | None: ...


class _Hole(_Item, Protocol):
    @property
    def span(self) -> tuple[PcbLayerRef, PcbLayerRef]: ...

    @property
    def layer_refs(self) -> tuple[PcbLayerRef, ...]: ...


class _ChildDiagnostic(Protocol):
    @property
    def code(self) -> str: ...

    @property
    def severity(self) -> Severity: ...

    @property
    def message(self) -> str: ...

    @property
    def source_object(self) -> object | None: ...


_Fetch = Callable[["PcbFabView", PcbLayerRef | None], object]


def _composition(view: PcbFabView) -> _Composition | None:
    """The view's composition, read once and kept on the view; None for a
    board without arrays and for a draw stage of a panel's copies, whose
    own arrays are not drawn (``draw_stage``)."""

    if view._embedded_composition_read:
        return view._embedded_composition
    composition = (
        _Composition(view)
        if view._composes_embedded_boards and view._pcbdoc.embedded_boards
        else None
    )
    view._embedded_composition = composition
    view._embedded_composition_read = True
    return composition


class _Composition:
    """A panel's board occurrences and the child boards they copy."""

    def __init__(self, view: PcbFabView) -> None:
        self._view = view
        self._panel_path = view._pcbdoc.filepath
        self._panel_copper = _copper_layers(view)
        self._panel_tokens = _layer_tokens(view)
        self._children: dict[Path, _Child | None] = {}
        self._child_variants: dict[tuple[Path, tuple[str, ...]], _Child | None] = {}
        self._child_docs: dict[Path, tuple[AltiumPcbDoc, str]] = {}
        self._child_params: dict[Path, tuple[tuple[str, str], ...] | None] = {}
        self._load_errors: dict[Path, Exception] = {}
        self._occurrences: list[tuple[PcbBoardOccurrence, _Child]] = []
        self._notes: list[_Note] = []
        self._errors: list[_Note] = []
        self._nets: dict[tuple[str, int], AltiumPcbNet] = {}
        self._board_views: dict[Path, PcbFabView] = {}
        # Each complete composed product, by query (``composes_embedded_boards``).
        self.composed: dict[tuple[object, ...], object] = {}
        records = view._pcbdoc.embedded_boards
        for source, record in zip(interpret_embedded_boards(records), records):
            self._add_record(source, record)

    def occurrences(self) -> PcbBoardOccurrences:
        return PcbBoardOccurrences(
            tuple(occurrence for occurrence, _ in self._occurrences),
            tuple(_diagnostic(note, None) for note in self._notes),
        )

    def mechanical_numbers(self) -> frozenset[int]:
        """The mechanical layers the child boards enable, as their copies land
        on the panel: a flipped copy's mechanical pairs swap."""

        numbers: set[int] = set()
        for occurrence, child in self._occurrences:
            board = child.view._pcbdoc.board
            if board is None:
                continue
            for number in board.enabled_mechanical_layer_numbers:
                token = child.panel_token(f"MECHANICAL{number}", occurrence.flipped)
                panel_number = coerce_pcb_layer_ref(token).number
                if panel_number is not None:
                    numbers.add(panel_number)
        return frozenset(numbers)

    def copy_profiles(self) -> tuple[tuple[PcbBoardOccurrence, PcbProfile], ...]:
        profiles: dict[Path, PcbProfile] = {}
        for _, child in self._occurrences:
            if child.path not in profiles:
                profiles[child.path] = child.view._profile()
        return tuple(
            (occurrence, profiles[child.path])
            for occurrence, child in self._occurrences
        )

    def film_faces(self, face: PcbLayerFace) -> tuple[tuple[int, PcbLayerRef], ...]:
        """Each distinct child board's face layers on ``face``
        (``embedded_film_faces``)."""

        found: dict[int, PcbLayerRef] = {}
        for child in self._children.values():
            if child is None:
                continue
            groups = face_groups(child.view._pcbdoc.layers(), face)
            for key, (ref, _) in groups.items():
                found.setdefault(key, ref)
        return tuple(found.items())

    def board_view(self, path: Path) -> PcbFabView | None:
        """A child board's view of its own, its arrays composed; the copies
        draw the child's uncomposed view instead (one level, AOD-043)."""

        child = self._children.get(path)
        if child is None:
            return None
        view = self._board_views.get(path)
        if view is None:
            from altium_monkey.fab.view.draw_stage import (
                child_draw_options,
                draw_stage,
            )

            # The copies' draw stage, unless the child has arrays of its own.
            view = draw_stage(
                child.view._pcbdoc,
                child_draw_options(
                    self._view,
                    project_parameters=self._child_project_parameters(path),
                ),
            )
            self._board_views[path] = view
        return view

    def compose(
        self, own: Drawn[object], layer_ref: PcbLayerRef | None, fetch: _Fetch
    ) -> Drawn[object]:
        """``own`` with each occurrence's child items placed into it: on
        ``layer_ref``, or the holes for None."""

        if layer_ref is None:
            return self._compose_holes(own, fetch)
        return self._compose_layer(own, layer_ref, fetch)

    def compose_graphics(
        self, drawn: Drawn[object], layer_ref: PcbLayerRef, fetch: _Fetch
    ) -> Drawn[object]:
        """Mechanical or Keep-Out layer artwork with each copy's child artwork placed."""

        from altium_monkey.fab.view.pcb_fab_view import Drawn

        items = cast("tuple[_Item, ...]", drawn.items)
        diagnostics = drawn.diagnostics
        placed: list[object] = []
        notes = [_diagnostic(note, layer_ref) for note in self._errors]
        ordinal = _next_ordinal(items)
        for occurrence, child in self._occurrences:
            child_ref = child.mechanical(layer_ref, occurrence.flipped)
            # The array's notes say which layers TRANSMITLAYERS leaves out.
            if child_ref.v7_saved_layer_id in occurrence.untransmitted_layers:
                continue
            child_items, child_notes = cast(
                "tuple[tuple[_Item, ...], tuple[_ChildDiagnostic, ...]]",
                fetch(child.view, child_ref),
            )
            placed.extend(
                self._place(item, occurrence, ordinal, layer_ref)
                for item in child_items
            )
            ordinal += _next_ordinal(child_items)
            # A child with no row and nothing on the layer adds nothing to say.
            kept = tuple(
                item
                for item in child_notes
                if child_items or item.code != UNREGISTERED_MECHANICAL
            )
            notes.extend(_child_diagnostics(kept, occurrence, layer_ref))
        return Drawn((*items, *placed), (*diagnostics, *notes))

    # Reading the records.

    def _note(
        self, code: str, severity: Severity, message: str, record: object
    ) -> None:
        note = _Note(code, severity, message, record)
        self._notes.append(note)
        if severity == "error":
            self._errors.append(note)

    def _add_record(self, source: PcbEmbeddedBoardSource, record: object) -> None:
        name = f"EmbeddedBoards6 record {source.record_index}"
        if source.kind is PcbEmbeddedBoardKind.VIEWPORT:
            self._note(
                VIEWPORT,
                "info",
                f"{name} is a viewport: Altium's fabrication outputs leave viewports out",
                record,
            )
            return
        for item in source.diagnostics:
            self._note(item.code.value, _severity(item.severity), item.message, record)
        placement = _placement(source)
        if placement is None:
            return
        if placement.rows < 1 or placement.columns < 1:
            self._note(
                EMPTY_ARRAY,
                "warning",
                f"{name} has {placement.rows} rows and {placement.columns} columns: no copies",
                record,
            )
            return
        child = self._child(source, record)
        if child is not None:
            self._add_occurrences(
                source.record_index, placement, child, source.untransmitted_layers
            )
            self._report_child_layers(source, placement, child, record)

    def _child(self, source: PcbEmbeddedBoardSource, record: object) -> _Child | None:
        stored = source.document_path or ""
        tried = child_board_candidates(self._panel_path, stored)
        found = next((path for path in tried if path.is_file()), None)
        if found is None:
            self._missing_child(source.record_index, stored, tried, None, record)
            return None
        resolved = found.resolve()
        if self._panel_path is not None and resolved == self._panel_path.resolve():
            self._note(
                CYCLE,
                "error",
                f"EmbeddedBoards6 record {source.record_index} names the panel itself "
                f"({resolved}): that array is not drawn",
                record,
            )
            return None
        forbidden_key = tuple(
            sorted(
                {
                    cleaned
                    for raw in source.untransmitted_parameters
                    if (cleaned := raw.strip(" \t\r\n").lstrip(".").lower())
                }
            )
        )
        variant_key = (resolved, forbidden_key)
        if variant_key not in self._child_variants:
            if resolved in self._load_errors:
                loaded = None
            else:
                loaded = self._load_child(resolved, forbidden_key)
            self._child_variants[variant_key] = loaded
            if resolved not in self._children or not forbidden_key:
                self._children[resolved] = loaded
        child = self._child_variants[variant_key]
        if child is None:
            error = self._load_errors[resolved]
            self._missing_child(source.record_index, stored, (resolved,), error, record)
        return child

    def _missing_child(
        self,
        record_index: int,
        stored: str,
        tried: tuple[Path, ...],
        error: Exception | None,
        record: object,
    ) -> None:
        """Report a missing child board (AOD-040, MISSING_CHILD_SEVERITY)."""

        where = ", ".join(str(path) for path in tried) or "nowhere: the path is empty"
        reason = (
            f"cannot be read ({error})"
            if error is not None
            else f"is not found (tried {where})"
        )
        self._note(
            CHILD_MISSING,
            MISSING_CHILD_SEVERITY,
            f"EmbeddedBoards6 record {record_index}: child board {stored!r} {reason}; "
            "its copies are not drawn (Altium writes no panel outputs then)",
            record,
        )

    def _child_project_parameters(
        self, path: Path
    ) -> tuple[tuple[str, str], ...] | None:
        if path not in self._child_params:
            from altium_monkey.fab.board_inputs import child_project_parameters

            self._child_params[path] = child_project_parameters(
                path,
                panel_project=self._view._project_path,
                panel_parameters=self._view._project_parameters_raw,
                policy=self._view._embedded_board_project_parameters,
            )
        return self._child_params[path]

    def _load_child(
        self, path: Path, forbidden_special_strings: tuple[str, ...] = ()
    ) -> _Child | None:
        from altium_monkey.fab.view.draw_stage import child_draw_options, draw_stage

        if path in self._child_docs:
            document, sha256 = self._child_docs[path]
        else:
            try:
                sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
                document = AltiumPcbDoc.from_file(path)
            except (OSError, ValueError) as error:
                self._load_errors[path] = error
                return None
            self._child_docs[path] = (document, sha256)
        # The copies draw the child's own content alone (AOD-043).
        view = draw_stage(
            document,
            child_draw_options(
                self._view,
                project_parameters=self._child_project_parameters(path),
                forbidden_special_strings=forbidden_special_strings,
            ),
            compose_embedded_boards=False,
        )
        return _Child(
            path=path,
            sha256=sha256,
            view=view,
            refs=_layer_refs(view),
            flip=_flip_map(tuple(_copper_layers(view)), _mechanical_pairs(document)),
            arrays=sum(
                1
                for item in interpret_embedded_boards(document.embedded_boards)
                if item.kind is PcbEmbeddedBoardKind.ARRAY
            ),
        )

    def _add_occurrences(
        self,
        record_index: int,
        placement: _Placement,
        child: _Child,
        untransmitted: tuple[int, ...],
    ) -> None:
        anchor = _anchor(child, placement)
        for row in range(placement.rows):
            for column in range(placement.columns):
                step_row, step_column = (
                    (placement.rows - 1 - row, placement.columns - 1 - column)
                    if placement.mirror
                    else (row, column)
                )
                occurrence = PcbBoardOccurrence(
                    id=f"e{record_index}[{row},{column}]",
                    record_index=record_index,
                    row=row,
                    column=column,
                    step_row=step_row,
                    step_column=step_column,
                    child_path=child.path,
                    child_sha256=child.sha256,
                    anchor=anchor,
                    to_panel=_transform(placement, anchor, step_row, step_column),
                    flipped=placement.mirror,
                    untransmitted_layers=frozenset(untransmitted),
                )
                self._occurrences.append((occurrence, child))

    def _report_untransmitted(
        self, source: PcbEmbeddedBoardSource, child: _Child, record: object
    ) -> None:
        """One info per layer the array's TRANSMITLAYERS leaves out of its
        copies, naming the array record, in the record's order: a board
        note, whichever layers the panel draws (Rust
        `Composition::report_child_layers`)."""

        tokens = {ref.v7_saved_layer_id: token for token, ref in child.refs.items()}
        for layer in dict.fromkeys(source.untransmitted_layers):
            self._note(
                LAYER_NOT_TRANSMITTED,
                "info",
                f"EmbeddedBoards6 record {source.record_index}: TRANSMITLAYERS "
                f"leaves {child.path.name}'s {tokens.get(layer) or _v7_token(layer)} "
                "out of its copies, as Altium does",
                record,
            )

    def _report_child_layers(
        self,
        source: PcbEmbeddedBoardSource,
        placement: _Placement,
        child: _Child,
        record: object,
    ) -> None:
        name = f"EmbeddedBoards6 record {source.record_index}"
        if child.arrays:
            self._note(
                NESTED_NOT_DRAWN,
                "info",
                f"{name}: {child.path.name} holds {child.arrays} embedded board "
                "arrays of its own; Altium's Gerber and NC drill draw one level of "
                "embedded boards (AOD-043), so they are not drawn",
                record,
            )
        if placement.mirror and len(_copper_layers(child.view)) > 2:
            self._note(
                FLIP_INNER_UNCONFIRMED,
                "warning",
                f"{name} flips a {len(_copper_layers(child.view))}-layer board: its inner "
                "layers are drawn in reverse stack order, a rule no capture confirms yet",
                record,
            )
        self._report_untransmitted(source, child, record)
        # A child layer the panel has no layer for is not drawn, and no Altium
        # capture shows what Altium writes for it: one board error, filed on
        # no layer of the panel's (the child's numbered mask and paste films
        # are its layers', which land on the panel's films; Rust
        # `report_absent_layers`).
        for token in child.refs:
            panel_token = child.panel_token(token, placement.mirror)
            if panel_token not in self._panel_tokens:
                self._notes.append(
                    _Note(
                        CHILD_LAYER_ABSENT,
                        "error",
                        f"{name}: the panel has no {panel_token} layer for "
                        f"{child.path.name}'s {token}; that layer's content is not "
                        "drawn, and no Altium capture shows what Altium writes for it",
                        record,
                    )
                )

    # Placing items.

    def _compose_layer(
        self, drawn: Drawn[object], layer_ref: PcbLayerRef, fetch: _Fetch
    ) -> Drawn[object]:
        own = cast("tuple[_Item, ...]", drawn.items)
        placed: list[object] = []
        diagnostics = [_diagnostic(note, layer_ref) for note in self._errors]
        fetched: dict[tuple[int, PcbLayerRef], Drawn[object] | None] = {}
        ordinal = _next_ordinal(own)
        for occurrence, child in self._occurrences:
            child_ref = child.layer(layer_ref.token, occurrence.flipped)
            if child_ref is None:
                continue
            # The array's notes say which layers TRANSMITLAYERS leaves out.
            if child_ref.v7_saved_layer_id in occurrence.untransmitted_layers:
                continue
            key = (id(child.view), child_ref)
            if key not in fetched:
                fetched[key] = cast(
                    "Drawn[object] | None", fetch(child.view, child_ref)
                )
            child_drawn = fetched[key]
            if child_drawn is None:
                # A mask or paste film the child has no substack facing.
                continue
            items = cast("tuple[_Item, ...]", child_drawn.items)
            placed.extend(
                self._place(item, occurrence, ordinal, layer_ref) for item in items
            )
            ordinal += _next_ordinal(items)
            diagnostics.extend(
                _child_diagnostics(child_drawn.diagnostics, occurrence, layer_ref)
            )
        # A plane's recipe: its operations name their region.
        if any(isinstance(getattr(item, "region_ref", None), str) for item in placed):
            diagnostics.append(_plane_warning(layer_ref))
        return _with_placed(drawn, placed, diagnostics)

    def _compose_holes(self, drawn: Drawn[object], fetch: _Fetch) -> Drawn[object]:
        own = cast("tuple[_Hole, ...]", drawn.items)
        placed: list[object] = []
        diagnostics = [_diagnostic(note, None) for note in self._errors]
        fetched: dict[Path, Drawn[object]] = {}
        ordinal = _next_ordinal(own)
        for occurrence, child in self._occurrences:
            if child.path not in fetched:
                fetched[child.path] = cast("Drawn[object]", fetch(child.view, None))
            child_drawn = fetched[child.path]
            holes = cast("tuple[_Hole, ...]", child_drawn.items)
            for hole in holes:
                placed.append(
                    self._place_hole(hole, occurrence, child, ordinal, diagnostics)
                )
            ordinal += _next_ordinal(holes)
            diagnostics.extend(
                _child_diagnostics(child_drawn.diagnostics, occurrence, None)
            )
        return _with_placed(drawn, placed, diagnostics)

    def _place(
        self,
        item: _Item,
        occurrence: PcbBoardOccurrence,
        base: int,
        layer_ref: PcbLayerRef | None,
        **changes: object,
    ) -> object:
        inner = item.board_copy
        to_board = occurrence.to_panel.compose(item.source_to_board)
        # A copy's stroke points are its child's stated points, placed by the
        # copy's stated placement and rounded once, as its lands are.
        stroke = stated_stroke(item)
        if stroke is not None:
            changes["geometry"] = stroke
            to_board = whole_offset(occurrence.to_panel)
        changes.update(
            id=f"{occurrence.id}/{item.id}",
            ordinal=base + item.ordinal,
            source_to_board=to_board,
            net=self._net(occurrence.id, item.net),
            board_copy=occurrence.id if inner is None else f"{occurrence.id}/{inner}",
        )
        if layer_ref is not None:
            changes["layer_ref"] = layer_ref
        region_ref = getattr(item, "region_ref", None)
        if isinstance(region_ref, str):
            changes["region_ref"] = f"{occurrence.id}/{region_ref}"
        return replace(cast("DataclassInstance", item), **changes)

    def _place_hole(
        self,
        hole: _Hole,
        occurrence: PcbBoardOccurrence,
        child: _Child,
        base: int,
        diagnostics: list[PcbFabDiagnostic],
    ) -> object:
        layers = [
            self._panel_copper.get(child.panel_token(ref.token, occurrence.flipped))
            for ref in hole.layer_refs
        ]
        ends = [
            self._panel_copper.get(child.panel_token(ref.token, occurrence.flipped))
            for ref in hole.span
        ]
        if None in layers or None in ends:
            diagnostics.append(_span_absent(occurrence, hole))
            return self._place(hole, occurrence, base, None)
        order = sorted(cast("list[tuple[int, PcbLayerRef]]", layers))
        span = sorted(cast("list[tuple[int, PcbLayerRef]]", ends))
        return self._place(
            hole,
            occurrence,
            base,
            None,
            span=(span[0][1], span[-1][1]),
            layer_refs=tuple(ref for _, ref in order),
        )

    def _net(self, occurrence_id: str, net: object | None) -> object | None:
        """The child net in one copy: a net of its own, named by the copy."""

        if not isinstance(net, AltiumPcbNet):
            return net
        key = (occurrence_id, id(net))
        qualified = self._nets.get(key)
        if qualified is None:
            qualified = copy(net)
            qualified.name = f"{occurrence_id}/{net.name}"
            self._nets[key] = qualified
        return qualified


def _placement(source: PcbEmbeddedBoardSource) -> _Placement | None:
    fields = (
        source.x,
        source.y,
        source.rotation_degrees,
        source.mirror,
        source.rows,
        source.columns,
        source.row_pitch,
        source.column_pitch,
        source.origin_anchor,
    )
    if any(value is None for value in fields):
        return None
    return _Placement(
        x=cast(int, source.x),
        y=cast(int, source.y),
        rotation_degrees=cast(float, source.rotation_degrees),
        mirror=cast(bool, source.mirror),
        rows=cast(int, source.rows),
        columns=cast(int, source.columns),
        row_pitch=cast(int, source.row_pitch),
        column_pitch=cast(int, source.column_pitch),
        origin_mode=int(cast(int, source.origin_anchor)),
    )


def _anchor(child: _Child, placement: _Placement) -> tuple[int, int]:
    """The child point on X, Y; a child without a Board6 record reads with
    its origin and outline at 0, 0, as its document does."""

    board = child.view._pcbdoc.board
    if board is None:
        return (0, 0)
    return child_anchor(board, placement.origin_mode, child_outline_points(board))


def _rotation(degrees: float) -> tuple[float, float]:
    quarter, remainder = divmod(degrees, 90.0)
    if remainder == 0.0:
        return ((1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0))[int(quarter) % 4]
    radians = math.radians(degrees)
    return (math.cos(radians), math.sin(radians))


def _nm(units: int) -> float:
    return units * _NM_PER_UNIT_NUMERATOR / _NM_PER_UNIT_DENOMINATOR


def _severity(severity: PcbEmbeddedBoardDiagnosticSeverity) -> Severity:
    return (
        "error" if severity is PcbEmbeddedBoardDiagnosticSeverity.ERROR else "warning"
    )


def _copper_layers(view: PcbFabView) -> dict[str, tuple[int, PcbLayerRef]]:
    """Each copper layer's token, stack index and identity, top to bottom,
    each once (``PcbFabView._physical_copper_layers``). The output layers of
    a board of several substacks run substack by substack, so their order is
    not the stack's (Rust ``embedded_boards::physical_copper``)."""

    return {
        ref.token: (index, ref)
        for index, ref in enumerate(view._physical_copper_layers())
    }


def _layer_refs(view: PcbFabView) -> dict[str, PcbLayerRef]:
    return {
        occurrence.layer.ref.token: occurrence.layer.ref
        for occurrence in view._output_layers()
    }


def _layer_tokens(view: PcbFabView) -> frozenset[str]:
    return frozenset(_layer_refs(view))


def _flip_map(
    copper: tuple[str, ...], mechanical: tuple[tuple[str, str], ...]
) -> dict[str, str]:
    """The layer each layer of a flipped board shows on: copper in reverse
    stack order, the top and bottom overlay, solder and paste swapped, and
    each of the board's mechanical layer pairs swapped."""

    flip = {
        token: copper[len(copper) - 1 - index] for index, token in enumerate(copper)
    }
    for top, bottom in (*_SIDE_PAIRS, *mechanical):
        flip[top], flip[bottom] = bottom, top
    return flip


def _mechanical_pairs(document: AltiumPcbDoc) -> tuple[tuple[str, str], ...]:
    """The board's mechanical layer pairs, ``MECHPAIRnL1`` with ``MECHPAIRnL2``,
    as layer tokens."""

    board = document.board
    record = board.raw_record if board is not None else None
    if not record:
        return ()
    ends: dict[str, dict[str, str]] = {}
    for key, value in record.items():
        match = _MECHPAIR_KEY.fullmatch(str(key).strip())
        if match is not None and str(value).strip():
            ends.setdefault(match[1], {})[match[2]] = str(value).strip().upper()
    return tuple(
        (pair["1"], pair["2"])
        for pair in ends.values()
        if "1" in pair and "2" in pair and pair["1"] != pair["2"]
    )


def _child_arguments(
    args: tuple[object, ...], layer_ref: PcbLayerRef | None
) -> tuple[object, ...]:
    """The panel draw's arguments on the child's layer."""

    if not args or layer_ref is None:
        return args
    return (layer_ref, *args[1:])


def _child_keywords(kwargs: Mapping[str, object]) -> dict[str, object]:
    """The panel query's options without its stack context: a child board
    is drawn from its own stack."""

    return {
        key: value
        for key, value in kwargs.items()
        if key not in ("source_stackup_ref", "board_region_stack_ref")
    }


def _next_ordinal(items: tuple[_Item, ...]) -> int:
    return max((item.ordinal for item in items), default=-1) + 1


def _diagnostic(
    note: _Note, layer_ref: PcbLayerRef | None, board_copy: str | None = None
) -> PcbFabDiagnostic:
    from altium_monkey.fab.view.pcb_fab_view import PcbFabDiagnostic

    return PcbFabDiagnostic(
        note.code, note.severity, note.message, layer_ref, note.record, board_copy
    )


def _v7_token(layer: int) -> str:
    """A V7 saved layer id's token, else the id."""

    try:
        return PcbLayerRef.from_v7_saved_layer_id(layer).token
    except (TypeError, ValueError):
        return f"layer {layer}"


def _span_absent(occurrence: PcbBoardOccurrence, hole: _Hole) -> PcbFabDiagnostic:
    return _diagnostic(
        _Note(
            CHILD_SPAN_ABSENT,
            "warning",
            f"{occurrence.id}/{hole.id}: the panel stack lacks a layer of the child "
            "hole's span; the hole keeps the child's span",
            None,
        ),
        None,
        occurrence.id,
    )


def _plane_warning(layer_ref: PcbLayerRef) -> PcbFabDiagnostic:
    return _diagnostic(
        _Note(
            PLANE_UNCONFIRMED,
            "warning",
            "child plane operations are placed at each copy; no capture shows "
            "Altium's plane film of a panel yet",
            None,
        ),
        layer_ref,
    )


def _child_diagnostics(
    diagnostics: Sequence[_ChildDiagnostic],
    occurrence: PcbBoardOccurrence,
    layer_ref: PcbLayerRef | None,
) -> Iterator[PcbFabDiagnostic]:
    """A child draw's diagnostics, named by the copy they apply to."""

    for item in diagnostics:
        yield _diagnostic(
            _Note(
                item.code,
                item.severity,
                f"{occurrence.id} ({occurrence.child_path.name}): {item.message}",
                item.source_object,
            ),
            layer_ref,
            occurrence.id,
        )


def _with_placed(
    drawn: Drawn[object],
    placed: list[object],
    diagnostics: list[PcbFabDiagnostic],
) -> Drawn[object]:
    """``drawn`` with the copies' items and notes after its own."""

    from altium_monkey.fab.view.pcb_fab_view import Drawn

    if not placed and not diagnostics:
        return drawn
    return Drawn((*drawn.items, *placed), (*drawn.diagnostics, *diagnostics))


__all__ = (
    "MISSING_CHILD_SEVERITY",
    "PcbBoardOccurrence",
    "PcbBoardOccurrences",
    "board_copy_profiles",
    "board_occurrences",
    "child_board_candidates",
    "child_board_view",
    "composes_embedded_boards",
    "composes_embedded_graphics",
    "occurrence_transform",
)
