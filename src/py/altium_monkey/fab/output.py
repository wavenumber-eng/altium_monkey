"""A Fab output in memory: its files (``FabFile``), the files the output
leaves out (``FabOmitted``) and its diagnostics, as ``FabOutput``.

A ``to_*`` call of ``Fab`` returns one; nothing touches the disk until
``FabOutput.write``, which writes every file that holds content into one
folder and never replaces a file unless asked.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from typing import Literal

from altium_monkey.fab_view_contracts.generated import FabDiagnostic

FabFileStatus = Literal["written", "partial", "empty", "unavailable"]


@dataclass(frozen=True, slots=True)
class FabFile:
    """One file of a Fab output.

    - ``name``: the file name, no folder.
    - ``data``: its bytes; empty for an ``unavailable`` file.
    - ``key``: the layer key it draws, None for a file drawn from no layer
      (the NC drill's files, the profile film's is ``PROFILE``).
    - ``role``: what it holds: a layer's role, or an NC drill file's kind
      (``round``, ``slot``, ``square``, ``board_edge_rout``,
      ``counterhole``).
    - ``status``: ``written``; ``partial``, where an error diagnostic names
      something it leaves out; ``empty``, written with nothing in it; or
      ``unavailable``, not made, with its ``cause``.
    - ``count``: what it holds: a layer file's items written, an NC drill
      file's holes or rout paths; None for an unavailable file.
    - ``diagnostics``: this file's own; the output's are on ``FabOutput``.
    - ``plated`` and ``span``: an NC drill file's plating and its drill
      span's end layers by name, where it has them.
    - ``encoding``: character encoding for ``text`` (``utf-8`` by default;
      ``cp1252`` for Altium's Pick and Place and PCB BOM CSVs).
    """

    name: str
    data: bytes
    key: str | None = None
    role: str | None = None
    status: FabFileStatus = "written"
    count: int | None = None
    cause: str | None = None
    diagnostics: tuple[FabDiagnostic, ...] = ()
    plated: bool | None = None
    span: tuple[str, str] | None = None
    encoding: str = "utf-8"

    @property
    def text(self) -> str:
        """The file's bytes decoded with ``encoding`` (UTF-8 by default;
        ``cp1252`` for Altium's Pick and Place and PCB BOM CSVs)."""

        # codec: the file's stated encoding, UTF-8 or the CSVs' cp1252
        return self.data.decode(self.encoding)


@dataclass(frozen=True, slots=True)
class FabOmitted:
    """A file the output does not make for a layer the board uses: the
    output, the file it would be, and why."""

    output: str
    files: str
    reason: str


class FabOutput(Mapping[str, FabFile]):
    """A Fab output's files by name, in the output's order, with its
    diagnostics and the files it leaves out.

    ``diagnostics`` holds every file's own diagnostics, then the output's.
    ``status`` is ``partial`` where an error diagnostic names something left
    out, ``empty`` where no file holds content, else ``written``."""

    __slots__ = ("_allow_subpaths", "_diagnostics", "_files", "_omitted")

    def __init__(
        self,
        files: Sequence[FabFile],
        diagnostics: Sequence[FabDiagnostic] = (),
        omitted: Sequence[FabOmitted] = (),
        *,
        allow_subpaths: bool = False,
    ) -> None:
        found: dict[str, FabFile] = {}
        seen_lower: dict[str, str] = {}
        for file in files:
            if allow_subpaths:
                require_relative_subpath(file.name)
                lowered = file.name.lower()
                if lowered in seen_lower:
                    raise ValueError(
                        f"a Fab output has colliding paths {seen_lower[lowered]!r} "
                        f"and {file.name!r}"
                    )
                seen_lower[lowered] = file.name
            if file.name in found:
                raise ValueError(f"a Fab output names {file.name!r} twice")
            found[file.name] = file
        self._files = found
        self._diagnostics = tuple(diagnostics)
        self._omitted = tuple(omitted)
        self._allow_subpaths = allow_subpaths

    def __getitem__(self, name: str) -> FabFile:
        return self._files[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._files)

    def __len__(self) -> int:
        return len(self._files)

    def __repr__(self) -> str:
        return f"FabOutput({list(self._files)!r}, status={self.status!r})"

    @property
    def diagnostics(self) -> tuple[FabDiagnostic, ...]:
        """Every file's diagnostics, in file order, then the output's own."""

        return (
            *(item for file in self._files.values() for item in file.diagnostics),
            *self._diagnostics,
        )

    @property
    def omitted(self) -> tuple[FabOmitted, ...]:
        """The files the output leaves out, each with why."""

        return self._omitted

    @property
    def status(self) -> Literal["written", "partial", "empty"]:
        """``partial`` where an error diagnostic names something left out,
        ``empty`` where no file holds content, else ``written``."""

        if any(item.severity == "error" for item in self.diagnostics):
            return "partial"
        if any(file.status in ("written", "partial") for file in self.values()):
            return "written"
        return "empty"

    def write(
        self, directory: str | PathLike[str], *, overwrite: bool = False
    ) -> tuple[Path, ...]:
        """Write every file that was made (not ``unavailable``) into
        ``directory``, creating it, and return their paths in order.

        Raises ``FileExistsError`` before writing anything when a file is
        already in the way, unless ``overwrite`` replaces it, and
        ``OSError`` when a file cannot be written."""

        folder = Path(directory)
        made = [file for file in self.values() if file.status != "unavailable"]
        targets = [folder / file.name for file in made]
        if not overwrite:
            for target in targets:
                if target.exists() or target.is_symlink():
                    raise FileExistsError(str(target))
        folder.mkdir(parents=True, exist_ok=True)
        mode = "wb" if overwrite else "xb"
        for target, file in zip(targets, made, strict=True):
            if self._allow_subpaths:
                target.parent.mkdir(parents=True, exist_ok=True)
            with target.open(mode) as stream:
                stream.write(file.data)
        return tuple(targets)


def require_relative_subpath(path: str) -> None:
    """Refuse a relative subpath that is empty, absolute, traverses upward, or
    contains any invalid path segment (``require_leaf_filename``)."""

    if not isinstance(path, str):
        raise TypeError("path must be str")
    if not path or path.startswith("/") or path.endswith("/") or "\\" in path:
        raise ValueError(f"subpath {path!r} must be a clean forward-slash relative path")
    segments = path.split("/")
    for segment in segments:
        require_leaf_filename(segment)


def require_leaf_filename(filename: str) -> None:
    """Refuse a file name that is not one plain leaf name: empty, a dot
    name, a trailing dot or space, a path, drive or device character, or a
    Windows device name (Rust ``output::require_leaf_filename``)."""

    if not isinstance(filename, str):
        raise TypeError("filename must be str")
    if not filename or filename in {".", ".."} or filename[-1] in {".", " "}:
        raise ValueError("file name must be an exact nonempty leaf name")
    if any(char in '/\\:<>"|?*' or ord(char) < 32 for char in filename):
        raise ValueError("file name must not contain path, drive or device syntax")
    device = filename.split(".", 1)[0].rstrip(" .").upper()
    if device in {"CON", "PRN", "AUX", "NUL"} or (
        len(device) == 4 and device[:3] in {"COM", "LPT"} and device[3] in "123456789"
    ):
        raise ValueError("file name must not name a Windows device")


__all__ = ["FabFile", "FabFileStatus", "FabOmitted", "FabOutput"]
