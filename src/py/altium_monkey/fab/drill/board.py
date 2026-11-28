"""A board's NC drill set lowered from its Fab view, the lowering of
``Fab.to_nc_drill`` (Rust ``drill::board``).

``nc_drill_files`` lowers the board's Fab view (``FabView``) with
``view_nc_drill``: Altium's file set, named ``<basename><suffix>``, each
file's ``.TX<n>`` from the view's drill pairs. Its diagnostics are the
view's of what the set drills, each naming its record: a missing child
board's error, the holes' and counterholes' (``diagnostics("holes")``),
where the set routs the board edge what the board says of a copy's rout,
then the writer's own (each hole within another, and each hole or
counterhole it cannot write), and the warning of a ``user`` datum on a board
that saves no finite user origin. It never stops on a hole: one the view
or Excellon cannot state is left out and named by an error diagnostic.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Literal

from msgspec import UNSET

from altium_monkey.fab.output import FabFile, require_leaf_filename
from altium_monkey.fab.view.embedded_boards import CHILD_MISSING
from altium_monkey.fab_view_contracts.generated import FabDiagnostic

from ._lowering import DrillOptions, NcDrillSet, view_nc_drill

if TYPE_CHECKING:
    from altium_monkey.fab.geometry.placed import FabWriterDiagnostic
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import FabNcDrillOptions

# What the board says of an embedded board copy's rout: the board-edge
# rout lists them when it is written.
_ROUT_CODES = frozenset(
    {
        "embedded_board_copy_without_outline",
        "embedded_board_copy_cutouts_not_routed",
        "item_not_stated",
    }
)


def nc_drill_files(
    view: FabView, options: FabNcDrillOptions, basename: str
) -> tuple[list[FabFile], list[FabDiagnostic]]:
    """The board's NC drill files lowered from its Fab view with
    ``options``, in memory, each named ``<basename><suffix>`` with its kind,
    plating, span and holes; and the set's diagnostics as the view states
    them. With ``board_edge_rout``, the board-edge rout, with the tool the
    view states. Raises ``ValueError`` for a basename that makes no plain
    leaf name."""

    from altium_monkey.fab.gerber.view_board import _output_translation

    require_leaf_filename(f"{basename}.TXT")
    offset = (int(options.offset_nm[0]), int(options.offset_nm[1]))
    shift = _output_translation(view, options.datum, offset)
    writer = DrillOptions(decimal_digits=options.decimal_digits, offset_nm=shift)
    drill = view_nc_drill(view, writer, board_edge_rout=options.board_edge_rout)
    files = [
        FabFile(
            name=f"{basename}{file.suffix}",
            data=file.text.encode("ascii"),
            role=file.kind,
            count=file.holes,
            plated=file.plated,
            span=file.span,
        )
        for file in drill.files
    ]
    return files, _view_set_diagnostics(view, drill, options.datum)


def _view_set_diagnostics(
    view: FabView, drill: NcDrillSet, datum: Literal["user", "absolute"]
) -> list[FabDiagnostic]:
    """The view's diagnostics the set states, then the writer's: a missing
    child board's errors, each record's once; the holes' and counterholes';
    where the set routs the board edge, what the board says of a copy's
    rout; the writer's own; and a ``user`` datum's warning on a board that
    saves no finite user origin. The board's notes are the ``board``
    scope's, which reads no font: the set draws no Text."""

    from altium_monkey.fab.gerber.view_board import _BoardNotes

    notes = view.diagnostics(scope="board")
    holes = view.diagnostics(scope="holes")
    routed = any(file.kind == "board_edge_rout" for file in drill.files)
    diagnostics: list[FabDiagnostic] = [
        *_once(item for item in (*notes, *holes) if item.code == CHILD_MISSING),
        *(item for item in holes if item.code != CHILD_MISSING),
        *(_copy_rout_notes(notes) if routed else ()),
        *_writer_diagnostics(view, drill.diagnostics),
    ]
    origin = _BoardNotes.stated(notes, datum).origin
    if origin is not None:
        diagnostics.append(origin)
    return diagnostics


def _copy_rout_notes(notes: Sequence[FabDiagnostic]) -> list[FabDiagnostic]:
    """What the board says of a copy's rout (``_ROUT_CODES``)."""

    return [
        item
        for item in notes
        if isinstance(item.copy, str) and item.code in _ROUT_CODES
    ]


def _once(items: Iterable[FabDiagnostic]) -> list[FabDiagnostic]:
    """A missing child board's errors, each record's once, however many
    layers report it."""

    seen: set[tuple[str, str, object]] = set()
    found: list[FabDiagnostic] = []
    for item in items:
        key = (item.code, item.message, item.copy)
        if key not in seen:
            seen.add(key)
            found.append(item)
    return found


def _writer_diagnostics(
    view: FabView, items: Sequence[FabWriterDiagnostic]
) -> list[FabDiagnostic]:
    """The writer's diagnostics as the view states them, of the holes, each
    naming the record of its hole or counterhole (by index)."""

    holes, counterholes = view.holes(), view.counterholes()
    found: list[FabDiagnostic] = []
    for item in items:
        listed = counterholes if item.code == "drill_counterhole_not_written" else holes
        named = listed[item.item_index] if 0 <= item.item_index < len(listed) else None
        found.append(
            FabDiagnostic(
                role="holes",
                severity=item.severity,
                code=item.code,
                source=named.source if named is not None else UNSET,
                step="s0",
                copy=named.copy if named is not None else UNSET,
                message=item.message,
            )
        )
    return found
