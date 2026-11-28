"""The installed fonts Altium's font rule judges a PCB TrueType text by (Rust
``altium_monkey_text::installed_fonts``): the standard Windows 11 list shipped
with the package, this machine's installed fonts on Windows, a recorded list,
and the font files and folders a caller names.

A list holds the installed TrueType (glyf) faces as Windows' GDI enumerates
them (EnumFontFamiliesExW, TRUETYPE_FONTTYPE); a CFF (OpenType PostScript)
face never counts. Each face has its family (as GDI enumerates it, cut to 31
characters), full name, weight and italic, and for a listed face its cell
metrics and stand-in. The CFF faces of this machine and of the caller's files
are kept apart (``installed_cff_faces``), only so that a report can say one
is installed. PCB text reads no environment variable.
"""

from __future__ import annotations

import atexit
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import logging
import threading
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

if TYPE_CHECKING:
    from ._gdi_fonts import GdiFace
    from fontTools.ttLib import TTFont

__all__ = [
    "InstalledCffFace",
    "InstalledFile",
    "InstalledFonts",
    "InstalledFontsKind",
    "InstalledTrueTypeFace",
]

SCHEMA = "installed_fonts.a0"
# GDI keeps a face name in LOGFONTW's 32 WCHARs: 31 characters and the NUL.
_FAMILY_LENGTH = 31
_STANDARD_LIST = Path(__file__).parent / "data" / "fonts" / "standard_windows_11.json"
_FONT_SUFFIXES = (".ttf", ".ttc", ".otf", ".otc")

InstalledFontsKind = Literal["standard", "standard and this machine", "recorded"]
# A variable font's named instance: its axis values by tag, each an OpenType
# 16.16 Fixed integer (the value times 65,536), as fvar stores it (Rust
# ``Variation``).
Variation = Mapping[str, int]

log = logging.getLogger(__name__)

_FONTTOOLS_HEAD_SILENCED_SUBSTRINGS = (
    "timestamp seems very low",
    "timestamp out of range",
    "extra bytes at the end of 'head' table",
)


class _FontToolsHeadTimestampFilter(logging.Filter):
    """Drop harmless third-party font `head` table timestamp warnings from fontTools."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno > logging.WARNING:
            return True
        message = record.getMessage()
        return not any(
            token in message for token in _FONTTOOLS_HEAD_SILENCED_SUBSTRINGS
        )


def silence_fonttools_head_warnings() -> None:
    """Attach the idempotent filter to `fontTools.ttLib.tables._h_e_a_d`."""
    head_logger = logging.getLogger("fontTools.ttLib.tables._h_e_a_d")
    if not any(
        isinstance(flt, _FontToolsHeadTimestampFilter) for flt in head_logger.filters
    ):
        head_logger.addFilter(_FontToolsHeadTimestampFilter())


silence_fonttools_head_warnings()


@dataclass(frozen=True)
class InstalledFile:
    """The file an installed face is drawn from (Rust ``InstalledFile``):
    its path, the face's index in a collection and a variable font's named
    instance, its axis values by tag as OpenType 16.16 Fixed integers
    (``Variation``). Rust draws a face of this machine
    whose data is outside the font folders from memory; Python, whose
    renderer reads files, from a copy in a folder of this process's, removed
    when it exits."""

    path: str
    face_index: int = 0
    variation: Variation | None = None


@dataclass(frozen=True)
class InstalledTrueTypeFace:
    """An installed TrueType face as GDI enumerates it (Rust
    ``InstalledTrueTypeFace``): its family, full name in the system's
    language, OS/2 weight and whether GDI takes it as italic; for a listed
    face its cell metrics (units per em, win ascent and descent, VDMX), its
    stand-in family and whether the stand-in has its metrics, and a variable
    font's named instance; ``path`` and ``face_index`` the file of a listed
    or given face, where this list knows one. ``installed_file()`` is the
    file the face is drawn from: for a face of this machine, read from the
    data GDI gives for it when a Text first draws from it."""

    family: str
    full_name: str
    weight: int
    italic: bool
    units_per_em: int | None = None
    win_ascent: int | None = None
    win_descent: int | None = None
    vdmx: bool = False
    stand_in: str | None = None
    metric_compatible: bool = False
    variation: Variation | None = None
    path: str | None = None
    face_index: int = 0
    _gdi: GdiFace | None = field(default=None, repr=False)

    def installed_file(self) -> InstalledFile | None:
        """The file this face is drawn from (Rust ``installed_file``): this
        machine's face's (``_machine_face_file``, read once per process),
        else the listed or given face's file; none otherwise. A file is
        taken only while it exists (a font uninstalled since is no file; one
        installed since is seen by the next process)."""
        if self._gdi is not None:
            found = _machine_face_file(self._gdi)
            if found is not None and os.path.isfile(found.path):
                return found
        if self.path is None or not os.path.isfile(self.path):
            return None
        return InstalledFile(self.path, self.face_index, self.variation)


@dataclass(frozen=True)
class InstalledCffFace:
    """An installed OpenType PostScript (CFF) face (Rust
    ``InstalledCffFace``): its family (name ID 1, cut to 31 characters), full
    name, weight and italic, and ``path``, the caller's file it is in (None
    for a face of this machine). Altium's font check and Windows' font mapper
    count TrueType faces only, so it never counts as installed; it is kept
    so that a report can say one is installed."""

    family: str
    full_name: str
    weight: int
    italic: bool
    path: str | None = None


def family_key(family: str) -> str:
    """A family as GDI matches a face name: trimmed, cut to 31 characters,
    without case (Unicode lowercase, as Rust ``family_key``)."""
    return family.strip()[:_FAMILY_LENGTH].lower()


@dataclass(frozen=True)
class InstalledFonts:
    """The installed-font list Altium's font rule reads (Rust
    ``InstalledFonts``).

    ``standard_windows()`` is the standard Windows 11 list alone, with none of
    this machine's font files; ``this_machine()`` (the views' default) adds
    this machine's installed fonts on Windows; ``from_json(path)`` reads a
    recorded list in their place. ``with_font_files`` and
    ``with_font_folders`` add the caller's TrueType faces, which count as
    installed and are drawn from those files. ``kind`` names the list; the
    caller's files and folders are ``font_files`` and ``font_folders``."""

    kind: InstalledFontsKind
    font_files: tuple[str, ...] = ()
    font_folders: tuple[str, ...] = ()
    _list: str = field(default=str(_STANDARD_LIST), repr=False)
    _machine: bool = field(default=False, repr=False)
    _machine_files: bool = field(default=False, repr=False)
    _added: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    _families: dict[str, tuple[InstalledTrueTypeFace, ...]] = field(
        init=False, repr=False, compare=False, default_factory=dict
    )

    @classmethod
    def standard_windows(cls) -> InstalledFonts:
        """The standard Windows 11 list alone: the same answer and the same
        drawing on every platform."""
        return cls("standard")

    @classmethod
    def this_machine(cls) -> InstalledFonts:
        """The standard list, plus this machine's installed fonts on Windows
        (on Linux and macOS the same as ``standard_windows()``)."""
        if sys.platform != "win32":
            return cls("standard")
        return cls("standard and this machine", _machine=True, _machine_files=True)

    @classmethod
    def from_json(cls, path: str | os.PathLike[str]) -> InstalledFonts:
        """A list read from an ``installed_fonts.a0`` file, in place of the
        standard list and this machine's; on Windows its faces are drawn from
        this machine's font folders where they hold the listed files."""
        listed = os.fspath(path)
        _read_list(listed)
        return cls("recorded", _list=listed, _machine_files=sys.platform == "win32")

    def with_font_files(
        self, paths: Iterable[str | os.PathLike[str]]
    ) -> InstalledFonts:
        """This list, plus the TrueType faces of these font files, drawn from
        them. ``paths`` is a list of paths; a single path is a TypeError."""
        added = _paths(paths)
        return replace(self, font_files=(*self.font_files, *added))

    def with_font_folders(
        self, paths: Iterable[str | os.PathLike[str]]
    ) -> InstalledFonts:
        """This list, plus the TrueType faces of the font files in these
        folders and their subfolders, drawn from them. ``paths`` is a list of
        paths; a single path is a TypeError."""
        added = _paths(paths)
        return replace(self, font_folders=(*self.font_folders, *added))

    def __post_init__(self) -> None:
        """A list's kind is what it holds: the constructors
        (``standard_windows``, ``this_machine``, ``from_json``) make each
        kind; any other combination is a ValueError."""
        standard = self._list == str(_STANDARD_LIST)
        consistent = {
            "standard": standard and not self._machine and not self._machine_files,
            "standard and this machine": standard
            and self._machine
            and self._machine_files,
            "recorded": not self._machine,
        }.get(self.kind, False)
        if not consistent:
            raise ValueError(
                f"an InstalledFonts of kind {self.kind!r} is made by its "
                "constructors: standard_windows(), this_machine() or from_json()"
            )

    def faces(self, family: str) -> tuple[InstalledTrueTypeFace, ...]:
        """The installed TrueType faces of a family, each full name once
        (without case): the listed faces, this machine's, then the caller's.
        A face of a full name already listed keeps its listed metrics and is
        drawn from the later face's file, where that face has one: the data
        GDI gives for this machine's (the listed file kept to fall back to),
        then the caller's file."""
        key = family_key(family)
        cached = self._families.get(key)
        if cached is None:
            cached = self._gather(key)
            self._families[key] = cached
        return cached

    def installed_cff_faces(self, family: str) -> tuple[InstalledCffFace, ...]:
        """The installed OpenType PostScript (CFF) faces of a family, each
        full name once (without case): this machine's (``this_machine()`` on
        Windows), then those of the caller's font files and folders and of a
        caller's font resolver's files (Rust ``installed_cff_faces``). They
        are not among ``faces`` and never count as installed. The standard
        and recorded lists hold TrueType faces only, so they give none of
        their own."""
        key = family_key(family)
        machine = _machine_cff_faces(key) if self._machine else ()
        given = [
            face
            for path in _given_paths(self.font_files, self.font_folders)
            for face in _file_cff_faces(path)
            if family_key(face.family) == key
        ]
        given += [
            replace(face, family=added)
            for added, path in self._added
            if family_key(added) == key
            for face in _file_cff_faces(path)
        ]
        faces: dict[str, InstalledCffFace] = {}
        for face in (*machine, *given):
            faces.setdefault(face.full_name.lower(), face)
        return tuple(faces.values())

    def is_standard(self, full_name: str) -> bool:
        """Whether a face of this full name is on the standard Windows list."""
        return full_name.lower() in _standard_names()

    def gives_file(self, path: str | os.PathLike[str]) -> bool:
        """Whether a font file is one the caller gave (Rust
        ``InstalledFonts::gives_file``): one of ``font_files``, a file in one
        of ``font_folders`` or their subfolders, or a file a caller's font
        resolver gave for a family; paths compared as absolute paths, without
        case on Windows."""
        wanted = _path_key(path)
        given = (*self.font_files, *(added for _, added in self._added))
        if any(_path_key(file) == wanted for file in given):
            return True
        return any(_is_under(wanted, _path_key(folder)) for folder in self.font_folders)

    def _with_family_files(self, family: str, paths: Iterable[str]) -> InstalledFonts:
        """This list, plus the TrueType faces of these files as faces of
        ``family`` (a caller's font resolver gives a family's files); the
        other families' faces already gathered are kept."""
        added = tuple((family, path) for path in paths)
        widened = replace(self, _added=(*self._added, *added))
        key = family_key(family)
        widened._families.update(
            (known, faces) for known, faces in self._families.items() if known != key
        )
        return widened

    def _gather(self, key: str) -> tuple[InstalledTrueTypeFace, ...]:
        listed = [
            self._listed_face(face)
            for face in _read_list(self._list)
            if family_key(face.family) == key
        ]
        machine = _machine_faces(key) if self._machine else ()
        given = [
            face
            for face in _given_faces(self.font_files, self.font_folders)
            if family_key(face.family) == key
        ]
        given += [
            replace(face, family=family)
            for family, path in self._added
            if family_key(family) == key
            for face in _file_faces(path)
        ]
        faces: dict[str, InstalledTrueTypeFace] = {}
        for face in (*listed, *machine, *given):
            name = face.full_name.lower()
            known = faces.get(name)
            if known is None:
                faces[name] = face
            elif face.path is not None:
                # A caller's file is the face's file.
                faces[name] = replace(
                    known,
                    path=face.path,
                    face_index=face.face_index,
                    variation=face.variation or known.variation,
                    _gdi=None,
                )
            elif face._gdi is not None:
                # This machine's face is drawn from the data GDI gives, the
                # listed file kept to fall back to.
                faces[name] = replace(known, _gdi=face._gdi)
        return tuple(faces.values())

    def _listed_face(self, face: InstalledTrueTypeFace) -> InstalledTrueTypeFace:
        """A listed face with its file in this machine's font folders, where
        this list reads them."""
        if not self._machine_files or face.path is None:
            return replace(face, path=None)
        found = _windows_font_file(face.path)
        return replace(face, path=found)


@lru_cache(maxsize=8)
def _read_list(path: str) -> tuple[InstalledTrueTypeFace, ...]:
    """The faces of an ``installed_fonts.a0`` list, each with its listed file
    name as its path (resolved by the list's owner). A file that is not such
    a list (Rust ``parse_list``: its schema, its ``recorded_on`` date, its
    ``faces`` array, each face's family, full name, weight and italic) is a
    ValueError naming why."""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"{path} is not an {SCHEMA} list: {error}") from error
    why = _not_a_list(payload)
    if why is not None:
        raise ValueError(f"{path} is not an {SCHEMA} list: {why}")
    try:
        return tuple(_listed(entry) for entry in payload["faces"])
    except (KeyError, TypeError) as error:
        why = error.args[0] if error.args else error
        raise ValueError(f"{path} is not an {SCHEMA} list: {why}") from error


def _not_a_list(payload: object) -> str | None:
    if not isinstance(payload, dict):
        return "it is not an object"
    if payload.get("schema") != SCHEMA:
        return f"its schema is not {SCHEMA}"
    if not isinstance(payload.get("recorded_on"), str):
        return "it has no recorded_on date"
    if not isinstance(payload.get("faces"), list):
        return "it has no faces array"
    return None


def _listed(entry: Mapping[str, object]) -> InstalledTrueTypeFace:
    def number(key: str) -> int | None:
        value = entry.get(key)
        return None if value is None else int(cast(int, value))

    def required(key: str, kind: type) -> object:
        value = entry.get(key)
        if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
            raise KeyError(f"a face without {key}")
        return value

    return InstalledTrueTypeFace(
        family=cast(str, required("family", str)),
        full_name=cast(str, required("full_name", str)),
        weight=cast(int, required("weight", int)),
        italic=cast(bool, required("italic", bool)),
        units_per_em=number("units_per_em"),
        win_ascent=number("win_ascent"),
        win_descent=number("win_descent"),
        vdmx=bool(entry.get("vdmx", False)),
        stand_in=cast("str | None", entry.get("stand_in")),
        metric_compatible=bool(entry.get("metric_compatible", False)),
        variation=_fixed_axes(
            cast("Mapping[str, float] | None", entry.get("variation"))
        ),
        path=cast("str | None", entry.get("file")),
        face_index=number("face_index") or 0,
    )


@lru_cache(maxsize=1)
def _standard_names() -> frozenset[str]:
    return frozenset(face.full_name.lower() for face in _read_list(str(_STANDARD_LIST)))


@lru_cache(maxsize=1)
def _font_folders() -> tuple[Path, ...]:
    """This machine's two font folders: all users' and the current user's,
    as the shell gives them (``_gdi_fonts.font_folders``; no environment
    variable is read), once per process."""
    from ._gdi_fonts import font_folders

    return font_folders()


@lru_cache(maxsize=1024)
def _windows_font_file(name: str) -> str | None:
    """A listed face's file in this machine's font folders, by its name."""
    for folder in _font_folders():
        candidate = folder / name
        if candidate.is_file():
            return str(candidate)
    return None


@lru_cache(maxsize=None)
def _machine_faces(key: str) -> tuple[InstalledTrueTypeFace, ...]:
    """This machine's installed TrueType faces of a family, as GDI
    enumerates them (Windows; ``_gdi_fonts.family_faces``), once per process:
    their names, weights, italic and units per em. A face's font data is read
    only when a Text draws from it (``InstalledTrueTypeFace.installed_file``)."""
    from ._gdi_fonts import family_faces

    return tuple(
        InstalledTrueTypeFace(
            family=face.family,
            full_name=face.full_name,
            weight=face.weight,
            italic=face.italic,
            units_per_em=face.units_per_em,
            _gdi=face,
        )
        for face in family_faces(key)
        if family_key(face.family) == key
    )


@lru_cache(maxsize=None)
def _machine_cff_faces(key: str) -> tuple[InstalledCffFace, ...]:
    """This machine's installed OpenType PostScript (CFF) faces of a family,
    as GDI enumerates them (Windows; ``_gdi_fonts.family_cff_faces``), once
    per process."""
    from ._gdi_fonts import family_cff_faces

    return tuple(
        InstalledCffFace(face.family, face.full_name, face.weight, face.italic)
        for face in family_cff_faces(key)
        if family_key(face.family) == key
    )


@lru_cache(maxsize=None)
def _machine_face_file(face: GdiFace) -> InstalledFile | None:
    """The file a face GDI enumerates is drawn from (Rust
    ``machine_face_file``), read once per process: the font-folder file
    holding exactly its font data (``_gdi_fonts.face_data``: a collection's,
    else the face's file's), else a copy of that data in this process's font
    folder (``_process_copy``); with the face's index in a collection (the
    face whose full name is the face's) and a variable font's named instance
    of that full name; none where GDI gives no data."""
    from fontTools.ttLib import TTCollection, TTFont

    from ._gdi_fonts import face_data

    data = face_data(face)
    if data is None:
        return None
    fonts = (
        TTCollection(io.BytesIO(data.data), lazy=True).fonts
        if data.collection
        else [TTFont(io.BytesIO(data.data), lazy=True)]
    )
    found: tuple[int, dict[str, float] | None] | None = None
    for index, font in enumerate(fonts):
        if "fvar" in font:
            instance = _named_instance(font, face.full_name, face.weight)
            if instance is not None:
                found = (index, instance)
                break
        elif _english_name(font, 4) == face.full_name:
            found = (index, None)
            break
    if found is None:
        return None
    path = _folder_file_of(data.data)
    if path is None:
        try:
            path = _process_copy(data.data, "ttc" if data.collection else "ttf")
        # A copy that cannot be written leaves the face to its next file.
        except OSError as error:
            log.warning("No copy of %s's font data: %s", face.full_name, error)
            return None
    return InstalledFile(path, found[0], found[1])


_PROCESS_FOLDER: list[tuple[Path, io.BufferedWriter]] = []
_PROCESS_FOLDER_LOCK = threading.Lock()
_FOLDER_PREFIX = "altium-installed-fonts-"
# The file a process keeps open in its folder while it lives: on Windows an
# open file cannot be deleted, so a live process's folder is left alone.
_LIVE = "live"


def _process_folder() -> Path:
    """This process's folder for copies of font data, named by its PID, made
    on first use and removed when it exits; dead processes' folders are
    removed first (``_remove_dead_folders``)."""
    with _PROCESS_FOLDER_LOCK:
        if not _PROCESS_FOLDER:
            _remove_dead_folders()
            folder = Path(tempfile.mkdtemp(prefix=f"{_FOLDER_PREFIX}{os.getpid()}-"))
            live = (folder / _LIVE).open("wb")
            atexit.register(_remove_folder, folder, live)
            _PROCESS_FOLDER.append((folder, live))
        return _PROCESS_FOLDER[0][0]


def _remove_folder(folder: Path, live: io.BufferedWriter) -> None:
    live.close()
    shutil.rmtree(folder, ignore_errors=True)


def _remove_dead_folders() -> None:
    """Remove the copy folders of processes that are gone: on Windows those
    whose live file can be deleted (a live process keeps it open), elsewhere
    those whose PID no longer runs."""
    for folder in Path(tempfile.gettempdir()).glob(f"{_FOLDER_PREFIX}*-*"):
        try:
            pid = int(folder.name[len(_FOLDER_PREFIX) :].split("-", 1)[0])
        except ValueError:
            continue
        if pid == os.getpid() or not folder.is_dir():
            continue
        if sys.platform == "win32":
            try:
                (folder / _LIVE).unlink(missing_ok=True)
            # The live file is open: its process runs.
            except OSError:
                continue
        elif _runs(pid):
            continue
        shutil.rmtree(folder, ignore_errors=True)


def _runs(pid: int) -> bool:
    """Whether a process of this PID runs (POSIX: signal 0 tests it)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _process_copy(data: bytes, suffix: str) -> str:
    """A file in this process's folder holding exactly ``data``: named by its
    SHA-256, reused only when its size and SHA-256 are the data's, else
    written under another name and renamed into place."""
    digest = hashlib.sha256(data).hexdigest()
    path = _process_folder() / f"{digest}.{suffix}"
    try:
        if path.stat().st_size == len(data) and (
            hashlib.sha256(path.read_bytes()).hexdigest() == digest
        ):
            return str(path)
    except OSError:
        pass
    staging = path.with_name(f"{digest}.{threading.get_ident()}.partial")
    staging.write_bytes(data)
    os.replace(staging, path)
    return str(path)


@lru_cache(maxsize=1)
def _folder_files_by_size() -> dict[int, tuple[Path, ...]]:
    """This machine's two font folders' files by size, read once."""
    by_size: dict[int, list[Path]] = {}
    for folder in _font_folders():
        if folder.is_dir():
            for entry in sorted(folder.iterdir()):
                if entry.is_file():
                    by_size.setdefault(entry.stat().st_size, []).append(entry)
    return {size: tuple(paths) for size, paths in by_size.items()}


def _folder_file_of(data: bytes) -> str | None:
    """The file of this machine's font folders holding exactly ``data``
    (Rust ``folder_file_of``); none for data from elsewhere, a packaged
    app's fonts."""
    for candidate in _folder_files_by_size().get(len(data), ()):
        try:
            if candidate.read_bytes() == data:
                return str(candidate)
        except OSError:
            continue
    return None


def _english_name(font: object, name_id: int) -> str | None:
    """A name as GDI enumerates it on an English system (Rust
    ``english_name``): the Windows English (US) record, else the first
    Windows record, else any."""
    names = [n for n in font["name"].names if n.nameID == name_id]  # type: ignore[index]
    windows = [n for n in names if n.platformID == 3]
    chosen = next((n for n in windows if n.langID == 0x0409), None) or (
        windows[0] if windows else (names[0] if names else None)
    )
    return None if chosen is None else chosen.toUnicode()


def _fixed_axes(axes: Mapping[str, float] | None) -> dict[str, int] | None:
    """Axis values in design units as 16.16 Fixed integers."""
    return None if axes is None else {tag: round(v * 65536) for tag, v in axes.items()}


def _named_instance(font: object, full_name: str, weight: int) -> dict[str, int] | None:
    """The axis values of the named instance of a variable font that GDI
    lists as ``full_name`` at ``weight`` (Rust ``gdi_named_instance``): GDI
    names an instance by the family and its own style words, in its order
    and without "Regular" (Segoe UI Variable's "Semibold Display" instance is
    "Segoe UI Variable Display Semibold", its default "Regular" instance at
    opsz 10.5 "Segoe UI Variable Text"), so an instance matches whose
    subfamily's words are among the full name's after the family's and whose
    weight axis, where it has one, is the weight; the one with the most such
    words is taken. Its axis values are 16.16 Fixed integers."""
    base = _english_name(font, 16) or _english_name(font, 1)
    if base is None:
        return None
    residual = _style_words(full_name) - _style_words(base)
    best: tuple[int, dict[str, int]] | None = None
    for instance in font["fvar"].instances:  # type: ignore[index]
        words = _style_words(_english_name(font, instance.subfamilyNameID) or "")
        if words - residual:
            continue
        axis = instance.coordinates.get("wght")
        if axis is not None and round(axis) != weight:
            continue
        if best is None or words.total() > best[0]:
            best = (
                words.total(),
                {
                    tag: round(value * 65536)
                    for tag, value in instance.coordinates.items()
                },
            )
    return None if best is None else best[1]


def _style_words(name: str) -> Counter[str]:
    """A name's words, without case and without "Regular"."""
    return Counter(word for word in name.lower().split() if word != "regular")


def _paths(paths: Iterable[str | os.PathLike[str]]) -> tuple[str, ...]:
    """A list of paths as strings; a single path is a TypeError, not the
    characters of its name."""
    if isinstance(paths, (str, bytes, os.PathLike)):
        raise TypeError("give a list of font paths, not a single path")
    return tuple(os.fspath(path) for path in paths)


def _given_paths(files: Sequence[str], folders: Sequence[str]) -> tuple[str, ...]:
    """The caller's font files, then the font files in the caller's folders
    and their subfolders."""
    paths = list(files)
    for folder in folders:
        paths += sorted(_folder_font_files(os.fspath(folder)))
    return tuple(paths)


def _folder_font_files(folder: str) -> list[str]:
    """The font files in a folder and its subfolders. A linked folder, a
    symbolic link or a Windows directory junction, is not walked, so a link
    back up the tree cannot loop; a linked file is read. A folder that cannot
    be listed is passed over."""

    found: list[str] = []
    pending = [folder]
    while pending:
        try:
            with os.scandir(pending.pop()) as listing:
                entries = list(listing)
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir():
                    # Python's own link test misses a junction; neither is walked.
                    if not (entry.is_symlink() or entry.is_junction()):
                        pending.append(entry.path)
                elif _font_file(entry):
                    found.append(entry.path)
            except OSError:
                continue
    return found


def _font_file(entry: os.DirEntry[str]) -> bool:
    """Whether a folder entry is a font file, linked or not."""

    return Path(entry.name).suffix.lower() in _FONT_SUFFIXES and entry.is_file()


def _path_key(path: str | os.PathLike[str]) -> str:
    """A path as ``gives_file`` compares it: absolute, normalized, without
    case on Windows."""
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _is_under(path: str, folder: str) -> bool:
    """Whether a path (``_path_key``) is in a folder or its subfolders."""
    try:
        return os.path.commonpath([path, folder]) == folder
    # Paths on different drives share no folder.
    except ValueError:
        return False


def _given_faces(
    files: Sequence[str], folders: Sequence[str]
) -> tuple[InstalledTrueTypeFace, ...]:
    """The TrueType faces of the caller's font files, then of the font files
    in the caller's folders and their subfolders."""
    return tuple(
        face for path in _given_paths(files, folders) for face in _file_faces(path)
    )


def _file_fonts(path: str) -> list[TTFont] | None:
    """The faces of a font file, a collection's in order; None for a file
    fontTools cannot read."""
    from fontTools.ttLib import TTCollection, TTFont

    try:
        with open(path, "rb") as handle:
            collection = handle.read(4) == b"ttcf"
        return (
            list(TTCollection(path, lazy=True).fonts)
            if collection
            else [TTFont(path, lazy=True)]
        )
    # A file fontTools cannot read has no faces to count.
    except Exception:
        return None


@lru_cache(maxsize=1024)
def _file_faces(path: str) -> tuple[InstalledTrueTypeFace, ...]:
    """Each TrueType (glyf) face of a font file, as GDI would enumerate it
    installed: its family (name ID 1, cut to 31 characters), English full
    name, weight, italic and cell metrics; a CFF face is left out, and a
    variable font gives its default instance. A file that cannot be read has
    none."""
    faces = []
    # A file of one face is face 0; a collection's faces are by index.
    for index, font in enumerate(_file_fonts(path) or []):
        face = _ttfont_face(font, path, index)
        if face is not None:
            faces.append(face)
    return tuple(faces)


@lru_cache(maxsize=1024)
def _file_cff_faces(path: str) -> tuple[InstalledCffFace, ...]:
    """Each OpenType PostScript (CFF) face of a font file (a ``CFF `` table
    and no ``glyf`` table), as GDI would enumerate it installed: its family
    (name ID 1, cut to 31 characters), English full name, weight and italic.
    A file that cannot be read has none."""
    faces = []
    for font in _file_fonts(path) or []:
        names = _ttfont_names(font)
        if names is None or "CFF " not in font or "glyf" in font:
            continue
        weight, italic = _ttfont_style(font)
        faces.append(InstalledCffFace(names[0], names[1], weight, italic, path))
    return tuple(faces)


def _ttfont_names(font: TTFont) -> tuple[str, str] | None:
    """A face's family, cut to 31 characters, and full name, as GDI
    enumerates them; None where it has neither."""
    if "name" not in font:
        return None
    family = _name(font, 1)
    full_name = _name(font, 4)
    if not family or not full_name:
        return None
    return family[:_FAMILY_LENGTH], full_name


def _ttfont_style(font: TTFont) -> tuple[int, bool]:
    """A face's weight and italic as GDI takes them: its OS/2 weight and
    fsSelection bit 0, else head macStyle's bold (700, else 400) and italic
    bits."""
    if "OS/2" in font:
        os2 = font["OS/2"]
        return int(getattr(os2, "usWeightClass")), bool(
            int(getattr(os2, "fsSelection")) & 1
        )
    mac_style = int(getattr(font["head"], "macStyle", 0))
    return (700 if mac_style & 1 else 400), bool(mac_style & 2)


def _ttfont_face(
    font: TTFont, path: str, face_index: int
) -> InstalledTrueTypeFace | None:
    names = _ttfont_names(font)
    if "glyf" not in font or names is None:
        return None
    family, full_name = names
    os2 = font["OS/2"] if "OS/2" in font else None
    weight, italic = _ttfont_style(font)
    return InstalledTrueTypeFace(
        family=family,
        full_name=full_name,
        weight=weight,
        italic=italic,
        units_per_em=int(font["head"].unitsPerEm),
        win_ascent=None if os2 is None else int(os2.usWinAscent),
        win_descent=None if os2 is None else int(os2.usWinDescent),
        vdmx="VDMX" in font,
        path=path,
        face_index=face_index,
    )


def _name(font: TTFont, name_id: int) -> str | None:
    """A name as GDI enumerates it on an English system: the Windows English
    (US) record, else the first Windows record, else any."""
    names = [record for record in font["name"].names if record.nameID == name_id]
    chosen = next(
        (r for r in names if r.platformID == 3 and r.langID == 0x0409),
        next((r for r in names if r.platformID == 3), names[0] if names else None),
    )
    return None if chosen is None else chosen.toUnicode()
