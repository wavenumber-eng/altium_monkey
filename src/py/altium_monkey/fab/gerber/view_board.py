"""A board's Gerber files from its Fab view's answers (``FabView``).

Each planned file (``_plan.GerberFilePlan``) is answered from the view: a
layer, a pad master or a drill pair's guide or drawing by its layer key
(``FabView.layer``), the profile film from the view's profile and its
``PROFILE`` key. The writer keeps its
own work: apertures, region cut-ins, the clean-up after grid snapping, X2
attributes and file names. A file's diagnostics are the view's of what it
draws (``FabView.diagnostics``) and the writer's of what it leaves out,
each naming the record it is about; its count is the items it wrote.
It never stops on one layer: a file that cannot be answered is
``unavailable`` with its cause.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal, Unpack, cast

from msgspec import UNSET

from altium_monkey.fab.geometry.placed import (
    PlacedLayer,
    PlacedItem,
    FabWriterDiagnostic,
)
from altium_monkey.fab.gerber._lowering import (
    GerberLayerImage,
    LoweringOptions,
    lower_items,
    lowered_view_layer,
    lowering_options,
    view_designators,
)
from altium_monkey.fab.gerber._profile import PROFILE_LAYER, view_profile_items
from altium_monkey.fab.output import FabFile
from altium_monkey.fab.view.embedded_boards import CHILD_MISSING
from altium_monkey.fab.view.layer_matrix import PROFILE_KEY
from altium_monkey.fab.virtual import (
    VirtualLayerOptions,
    VirtualLayerResult,
    build_profile_with_cutout_callouts,
    build_virtual_layer,
    canonical_virtual_layer_key,
    is_virtual_layer_key,
    virtual_layer_spec,
)
from altium_monkey.fab_view_contracts.generated import (
    FabDiagnostic,
    FabDiagnosticRole,
    FabGerberOptions,
    GerberOptions,
)

if TYPE_CHECKING:
    from altium_monkey.fab.gerber._plan import PlannedFile
    from altium_monkey.fab.view.queries import FabView

# The roles whose file draws its planned key as it is.
_KEYED_ROLES = frozenset({"pad_master", "drill_guide", "drill_drawing"})
_DRILL_ROLES = frozenset({"drill_guide", "drill_drawing"})
# The view's warning of a board that saves no finite user origin.
_USER_ORIGIN_UNAVAILABLE = "user_origin_unavailable"
_BOARD_STEP = "s0"


@dataclass(frozen=True, slots=True)
class _Target:
    role: str
    key: str | None
    empty: PlacedLayer | None = None


def view_gerbers(
    view: FabView,
    files: Sequence[PlannedFile],
    *,
    x2_attributes: bool,
    datum: Literal["user", "absolute"],
    offset_nm: tuple[int, int],
    decimal_digits: int,
    output_set: tuple[str, datetime],
    profile_cutouts: bool = False,
    virtual_options: VirtualLayerOptions | None = None,
) -> list[FabFile]:
    """Each planned file lowered from the view, in memory, with its role,
    status, count, cause and diagnostics; an unavailable one holds no bytes.
    Every file is lowered before the board's diagnostics are read, which
    then reuse its drawn layers."""

    shift = _output_translation(view, datum, offset_nm)
    options = LoweringOptions(
        decimal_digits=decimal_digits,
        offset_nm=shift,
        x2_attributes=x2_attributes,
        same_coordinates=output_set[0],
        creation_date=output_set[1],
    )
    designators = view_designators(view) if x2_attributes else {}
    lowered: list[tuple[PlannedFile, _Target | str, _Lowered | str]] = []
    for file in files:
        target = _planned_target(view, file)
        image = (
            target
            if isinstance(target, str)
            else _lowered(
                view,
                target,
                (options, designators),
                profile_cutouts=profile_cutouts,
                virtual_options=virtual_options,
            )
        )
        lowered.append((file, target, image))
    board = _BoardNotes.of(view, datum)
    return [
        _planned_file(file, _made(view, target, image, board))
        for file, target, image in lowered
    ]


def _planned_target(view: FabView, file: PlannedFile) -> _Target | str:
    """What a planned file draws: the profile film, a pad master's or drill
    film's key, a virtual layer key, or a board layer's (``_key_target``)."""

    if file.role == "profile":
        return _Target("profile", None)
    if file.role in _KEYED_ROLES:
        return _Target(file.role, file.key)
    assert file.key is not None
    if is_virtual_layer_key(file.key):
        spec = virtual_layer_spec(file.key)
        return _Target(spec.role, spec.key)
    return _key_target(view, file.key)


def _planned_file(file: PlannedFile, made: _Made) -> FabFile:
    return FabFile(
        name=file.name,
        data=made.data if made.data is not None else b"",
        key=file.key,
        role=made.role or file.role,
        status=made.status,
        count=made.count,
        cause=made.cause,
        diagnostics=made.diagnostics,
    )


def view_gerber_file(
    view: FabView,
    key: str,
    *,
    virtual_options: VirtualLayerOptions | None = None,
    **options: Unpack[GerberOptions],
) -> FabFile:
    """The Gerber file of the view's layer ``key`` (``PROFILE``: the
    profile film), named by its key and lowered with ``options`` as
    ``Fab.to_gerbers`` lowers each file of its set: its role, status, count,
    cause, diagnostics and bytes. A test seam, not an API (Rust
    ``FabView::gerber_file``): a row judges one file of a view read from its
    edited dump."""

    from altium_monkey.fab.fab import decoded_options

    gerber = decoded_options(options, FabGerberOptions)
    lowering = lowering_options(view, gerber)
    designators = view_designators(view) if lowering.x2_attributes else {}
    target = _key_target(view, key)
    image = (
        target
        if isinstance(target, str)
        else _lowered(
            view,
            target,
            (lowering, designators),
            profile_cutouts=gerber.profile_cutouts,
            virtual_options=virtual_options,
        )
    )
    made = _made(view, target, image, _BoardNotes.of(view, gerber.datum))
    resolved_key = (
        None if key == PROFILE_KEY else (canonical_virtual_layer_key(key) or key)
    )
    return FabFile(
        name=key,
        data=made.data if made.data is not None else b"",
        key=resolved_key,
        role=made.role,
        status=made.status,
        count=made.count,
        cause=made.cause,
        diagnostics=made.diagnostics,
    )


def _key_target(view: FabView, key: str) -> _Target | str:
    """What the file of a layer key draws, or why it cannot be answered:
    the profile film, the view's row of the key, or the empty film of a
    mechanical layer the board neither enables nor uses."""

    if key == PROFILE_KEY:
        return _Target("profile", None)
    if is_virtual_layer_key(key):
        spec = virtual_layer_spec(key)
        return _Target(spec.role, spec.key)
    row = next((row for row in view.layers() if row.key == key), None)
    if row is not None:
        return _Target(row.role, key)
    number = key.removeprefix("MECHANICAL")
    if number != key and number.isdigit():
        return _Target(
            "mechanical", None, PlacedLayer(f"Mechanical {int(number)}", "mechanical")
        )
    return f"no_output_layer: the Fab view has no layer {key!r}"


def _output_translation(
    view: FabView, datum: Literal["user", "absolute"], offset: tuple[int, int]
) -> tuple[float, float]:
    """The offset added to every board coordinate: the given offset less
    the board's user origin for the ``user`` datum (Source zero for a board
    that saves no finite one, as ``board()`` states it)."""

    dx, dy = float(offset[0]), float(offset[1])
    if datum == "absolute":
        return (dx, dy)
    origin = view.board().origin
    return (dx - origin.x, dy - origin.y)


@dataclass(frozen=True, slots=True)
class _BoardNotes:
    """What the board's own diagnostics add to the files: a missing child
    board's error on every file but the profile film's, and the warning of
    a ``user`` datum on a board that saves no finite user origin."""

    child: tuple[FabDiagnostic, ...]
    origin: FabDiagnostic | None

    @classmethod
    def of(cls, view: FabView, datum: Literal["user", "absolute"]) -> _BoardNotes:
        return cls.stated(view.diagnostics(scope="board"), datum)

    @classmethod
    def stated(
        cls, board: Sequence[FabDiagnostic], datum: Literal["user", "absolute"]
    ) -> _BoardNotes:
        """The notes from the board's diagnostics."""

        child = tuple(item for item in board if item.code == CHILD_MISSING)
        unavailable = datum == "user" and any(
            item.code == _USER_ORIGIN_UNAVAILABLE for item in board
        )
        origin = (
            FabDiagnostic(
                role="board",
                severity="warning",
                code="gerber_user_origin_unavailable",
                step=_BOARD_STEP,
                message="The board has no finite user origin; Gerbers use Source zero.",
            )
            if unavailable
            else None
        )
        return cls(child, origin)


@dataclass(frozen=True, slots=True)
class _Lowered:
    image: GerberLayerImage
    items: tuple[PlacedItem, ...]
    virtual_diagnostics: tuple[FabDiagnostic, ...] = ()


def _lowered(
    view: FabView,
    target: _Target,
    lowering: tuple[LoweringOptions, Mapping[str, str]],
    *,
    profile_cutouts: bool = False,
    virtual_options: VirtualLayerOptions | None = None,
) -> _Lowered | str:
    """One request's image; a failure costs only this request."""

    try:
        image, items, virtual_diagnostics = _image(
            view,
            target,
            lowering,
            profile_cutouts=profile_cutouts,
            virtual_options=virtual_options,
        )
    except (ValueError, ArithmeticError) as error:
        return f"{type(error).__name__}: {error}"
    return _Lowered(image, items, virtual_diagnostics)


@dataclass(frozen=True, slots=True)
class _Made:
    """A file's outcome and bytes; none for a file not written."""

    role: str | None
    status: Literal["written", "partial", "empty", "unavailable"]
    count: int | None
    cause: str | None
    diagnostics: tuple[FabDiagnostic, ...]
    data: bytes | None


def _made(
    view: FabView,
    target: _Target | str,
    lowered: _Lowered | str,
    board: _BoardNotes,
) -> _Made:
    """One file's outcome and bytes."""

    if isinstance(target, str):
        return _Made(None, "unavailable", None, target, (), None)
    if isinstance(lowered, str):
        return _Made(target.role, "unavailable", None, lowered, (), None)
    image, items = lowered.image, lowered.items
    written = [_writer_diagnostic(item, target, items) for item in image.diagnostics]
    diagnostics = [
        *lowered.virtual_diagnostics,
        *_stated(view, target, items, board.child),
        *written,
    ]
    if board.origin is not None:
        diagnostics.append(board.origin)
    count = _count(image)
    errors = any(item.severity == "error" for item in diagnostics)
    status: Literal["written", "partial", "empty"] = (
        "partial" if errors else "written" if count else "empty"
    )
    return _Made(
        target.role,
        status,
        count,
        None,
        tuple(diagnostics),
        image.text.encode("ascii"),  # codec: Gerber text is ASCII
    )


def _image(
    view: FabView,
    target: _Target,
    lowering: tuple[LoweringOptions, Mapping[str, str]],
    *,
    profile_cutouts: bool = False,
    virtual_options: VirtualLayerOptions | None = None,
) -> tuple[GerberLayerImage, tuple[PlacedItem, ...], tuple[FabDiagnostic, ...]]:
    options, designators = lowering
    if target.role == "profile":
        use_cutout_callouts = profile_cutouts or (
            virtual_options is not None and virtual_options.cutouts.on_profile
        )
        items = tuple(
            build_profile_with_cutout_callouts(
                view,
                virtual_options
                if virtual_options is not None
                else VirtualLayerOptions(),
            )
            if use_cutout_callouts
            else view_profile_items(view)
        )
        return lower_items(items, PROFILE_LAYER, options), items, ()
    if target.empty is not None:
        return lower_items((), target.empty, options), (), ()
    assert target.key is not None
    if is_virtual_layer_key(target.key):
        result: VirtualLayerResult = build_virtual_layer(
            view, target.key, virtual_options
        )
        return (
            lower_items(result.placed, result.layer, options),
            result.placed,
            result.diagnostics,
        )
    img, placed_items = lowered_view_layer(view, target.key, options, designators)
    return img, placed_items, ()


def _count(image: GerberLayerImage) -> int:
    """The items written, less those of which the writer left a part out."""

    failed = {item.item_index for item in image.diagnostics if item.severity == "error"}
    return len(set(image.written_items) - failed)


def _writer_diagnostic(
    item: FabWriterDiagnostic, target: _Target, items: Sequence[PlacedItem]
) -> FabDiagnostic:
    """A writer's diagnostic as the view states one, on the file's layer,
    naming the record of the item it is about."""

    record = item.item_id
    if not record and 0 <= item.item_index < len(items):
        record = items[item.item_index].id
    return FabDiagnostic(
        role=cast(FabDiagnosticRole, target.role),
        layer_key=target.key if target.key is not None else UNSET,
        severity=item.severity,
        code=item.code,
        source=record if record else UNSET,
        step=_BOARD_STEP,
        message=item.message,
    )


def _stated(
    view: FabView,
    target: _Target,
    items: Sequence[PlacedItem],
    child: Sequence[FabDiagnostic],
) -> list[FabDiagnostic]:
    """The view's diagnostics of what a file draws: the profile's for the
    profile film; a layer's for its file; for a drill guide or drawing its
    film's and those of the holes and counterholes it marks, with the
    holes' board errors. Every file but the profile film's carries a
    missing child board's error."""

    if target.role == "profile":
        return [*view.diagnostics(scope="PROFILE"), *view.diagnostics(scope="profile")]
    if target.key is not None and is_virtual_layer_key(target.key):
        return list(child)
    if target.key is None:
        return []
    stated = [*child, *view.diagnostics(scope=target.key)]
    if target.role in _DRILL_ROLES:
        stated.extend(_marked_holes(view, items))
    return stated


def _marked_holes(view: FabView, items: Sequence[PlacedItem]) -> list[FabDiagnostic]:
    """The holes' diagnostics of the holes and counterholes a drill film
    marks, by record, and the holes' board errors."""

    marked = {item.id for item in items if item.id}
    return [
        item
        for item in view.diagnostics(scope="holes")
        if (isinstance(item.source, str) and item.source in marked)
        or (item.severity == "error" and _board_level(item))
    ]


def _board_level(item: FabDiagnostic) -> bool:
    """Whether a diagnostic is of the board itself: of no record, no copy,
    or of an embedded board array."""

    if isinstance(item.source, str):
        return item.source.startswith("embedded_board.")
    return not isinstance(item.copy, str)


__all__ = ["view_gerber_file", "view_gerbers"]
