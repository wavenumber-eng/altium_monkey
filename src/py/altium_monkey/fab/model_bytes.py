"""The bytes of the embedded STEP models a board's Fab view names.

The view names each embedded model a step's bodies draw (``models()``): its
id ``model.<index>``, name, checksum and the SHA-256 of its decompressed
STEP payload. The bytes stay in the board: the view's own step's in the
board itself (``FabView.model_bytes``), a child step's (``child(step)``) in
the child board file its panel's array finds. ``fab_step_model_bytes``
reads a step's models from there in one read of its board's model storage,
and ``fab_model_bytes`` one model; each is returned only when its SHA-256
is the one the view states.
Rust's ``altium_monkey_fab::model_bytes`` is their twin.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from altium_monkey.altium_pcb_embedded_board import (
    AltiumPcbEmbeddedBoard,
    PcbEmbeddedBoardKind,
    interpret_embedded_boards,
)
from altium_monkey.altium_pcbdoc_model_storage import PcbDocModelStorage
from altium_monkey.fab.view.embedded_boards import child_board_candidates

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import FabFileIdentity, FabModel

# The view states no step of that id.
STEP_NOT_FOUND = "step_not_found"
# The step lists no model of that id.
MODEL_NOT_FOUND = "model_not_found"
# No array of the board finds a file of the child step's name and SHA-256.
BOARD_NOT_FOUND = "board_not_found"
# The step's board cannot be read, or holds no such embedded model.
MODEL_UNREADABLE = "model_unreadable"
# The model's decompressed bytes are not the SHA-256 the view states.
MODEL_CHANGED = "model_changed"

_MODEL_ID_PREFIX = "model."


class PcbFabModelBytesError(ValueError):
    """Why ``fab_step_model_bytes`` or ``fab_model_bytes`` returns no
    bytes, by ``code``: ``step_not_found``, ``model_not_found``,
    ``board_not_found``, ``model_unreadable`` or ``model_changed``. Rust
    ``PcbFabModelBytesError`` has the same codes. The message says it for
    a person and is not part of the contract."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def fab_step_model_bytes(
    view: FabView, step: str, models: Sequence[str] | None = None
) -> dict[str, bytes]:
    """The decompressed bytes of the embedded STEP models of ``step`` that
    ``view`` names, by model id in the step's order: every model the step
    lists, or those of ``models``.

    The view's own step (``board()``) reads the board's models; a child
    step (``child(step)``) reads its child board, the file one of the
    board's embedded board arrays finds as the Fab view finds it (beside
    the board, then at the stored path) whose name and SHA-256 are the
    step's board's, its model storage alone (``PcbDocModelStorage``) in one
    read. Each model's bytes must hash to its ``sha256``. Raises
    ``PcbFabModelBytesError`` (a ValueError) when the view states no such
    step or model, the step's board is not found or cannot be read (a view
    read back from its dump holds no board), or for the first model whose
    bytes are not the ones the view states, and returns no bytes then.
    """

    own = view.board().step == step
    stepped = view if own else view.child(step)
    if stepped is None:
        raise PcbFabModelBytesError(
            STEP_NOT_FOUND, f"The Fab view states no step {step!r}."
        )
    board = stepped.board().file
    named = _named_models(stepped.models(), step, models)
    if not named:
        return {}

    def unreadable(model: str, error: Exception) -> PcbFabModelBytesError:
        return PcbFabModelBytesError(
            MODEL_UNREADABLE,
            f"Step {step!r}'s board {board.file_name!r} gives no "
            f"model {model!r}: {error}",
        )

    found: dict[str, bytes] = {}
    if own:
        for model, _ in named:
            try:
                payload = view.model_bytes(model.id)
            except (IndexError, ValueError) as error:
                raise unreadable(model.id, error) from error
            found[model.id] = _checked(model, step, payload)
        return found
    # Only the child board's model storage is read: the models are the ones
    # the whole board gives, without reading its records.
    data = _child_board_bytes(view, step, board)
    try:
        storage = PcbDocModelStorage.from_bytes(data)
    except ValueError as error:
        raise unreadable(named[0][0].id, error) from error
    for model, index in named:
        try:
            payload = storage.embedded_model_payload(index)
        except (IndexError, ValueError) as error:
            raise unreadable(model.id, error) from error
        found[model.id] = _checked(model, step, payload)
    return found


def fab_model_bytes(view: FabView, step: str, model: str) -> bytes:
    """The decompressed bytes of the one embedded STEP model ``model`` of
    ``step`` (``fab_step_model_bytes`` for that model alone)."""

    return fab_step_model_bytes(view, step, (model,))[model]


def _named_models(
    listed: Sequence[FabModel], step: str, models: Sequence[str] | None
) -> list[tuple[FabModel, int]]:
    """The step's models ``models`` names (all without it), each with its
    embedded model's index, in the step's order."""

    wanted = None if models is None else set(models)
    missing = sorted((wanted or set()) - {each.id for each in listed})
    named: list[tuple[FabModel, int]] = []
    for each in listed:
        if wanted is not None and each.id not in wanted:
            continue
        index = _model_index(each.id)
        if index is None:
            missing.append(each.id)
            continue
        named.append((each, index))
    if missing:
        raise PcbFabModelBytesError(
            MODEL_NOT_FOUND, f"Step {step!r} lists no model {missing[0]!r}."
        )
    return named


def _checked(model: FabModel, step: str, payload: bytes) -> bytes:
    """The payload, when it hashes to the SHA-256 the view states."""

    digest = hashlib.sha256(payload).hexdigest()
    if digest != model.sha256:
        raise PcbFabModelBytesError(
            MODEL_CHANGED,
            f"Model {model.id!r} of step {step!r} ({model.name!r}) has "
            f"SHA-256 {digest}, not the {model.sha256} the view states.",
        )
    return payload


def _model_index(model: str) -> int | None:
    """The embedded model's index a model id names (``model.<index>``)."""

    text = model.removeprefix(_MODEL_ID_PREFIX)
    if text == model or not (text.isascii() and text.isdigit()):
        return None
    return int(text)


def _child_board_bytes(view: FabView, step: str, board: FabFileIdentity) -> bytes:
    """The bytes of the child board an array of the view's board finds whose
    name and SHA-256 are ``board``'s."""

    try:
        document = view._draw._pcbdoc
    except ValueError as error:
        raise PcbFabModelBytesError(
            MODEL_UNREADABLE, f"Step {step!r}'s panel cannot be read: {error}"
        ) from error
    if document.filepath is None:
        raise PcbFabModelBytesError(
            MODEL_UNREADABLE,
            f"Step {step!r}'s panel cannot be read: the board was read from no file",
        )
    panel = Path(document.filepath)
    found = _child_board(panel, document.embedded_boards, board)
    if found is None:
        raise PcbFabModelBytesError(
            BOARD_NOT_FOUND,
            f"No embedded board array of {panel.name!r} finds step "
            f"{step!r}'s board {board.file_name!r} with SHA-256 "
            f"{board.sha256}.",
        )
    return found


def _child_board(
    panel: Path, records: Sequence[AltiumPcbEmbeddedBoard], board: FabFileIdentity
) -> bytes | None:
    """The bytes of the child board an array of the panel finds whose
    resolved file name and SHA-256 are ``board``'s, or None."""

    for source in interpret_embedded_boards(records):
        if source.kind is not PcbEmbeddedBoardKind.ARRAY:
            continue
        tried = child_board_candidates(panel, source.document_path or "")
        found = next((path for path in tried if path.is_file()), None)
        if found is None or found.resolve().name != board.file_name:
            continue
        try:
            data = found.read_bytes()
        except OSError:
            continue
        if hashlib.sha256(data).hexdigest() == board.sha256:
            return data
    return None


__all__ = (
    "BOARD_NOT_FOUND",
    "MODEL_CHANGED",
    "MODEL_NOT_FOUND",
    "MODEL_UNREADABLE",
    "STEP_NOT_FOUND",
    "PcbFabModelBytesError",
    "fab_model_bytes",
    "fab_step_model_bytes",
)
