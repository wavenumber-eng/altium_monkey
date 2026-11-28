"""The file a PCB TrueType face's glyphs are read from (Rust
``altium_monkey_text::truetype_text::face_file``).

The PCB font spec's "The Face File" (the canonical format's PCB fonts
concern): a registered record draws from its copy; an installed face from
its installed file, else its metric-compatible stand-in, else the board's
copy with its full name, else its class stand-in; Arial from its installed
file, else Arimo. A stand-in is drawn at the Windows face's cell and in its
style: a copy of the bundled file whose OS/2 win ascent and descent, weight
and italic, and VDMX presence are the listed face's. A collection's face is
read from the collection at its index. A variable font's named instance is
drawn as that instance, a static copy at its axis values. Every copy is made
once per process, in the process's own folder (``_process_copy``). No Linux
or macOS system font and no environment variable is read.
"""

from __future__ import annotations

import io
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from fontTools.ttLib import TTFont

    from ._altium_font_mapping import EmbeddedFontRecord
    from .altium_installed_fonts import InstalledFonts, InstalledTrueTypeFace

__all__ = [
    "FaceFile",
    "FaceFileSource",
    "WindowsCell",
    "face_advances_differ",
    "pcb_stand_in_class",
]

log = logging.getLogger(__name__)

FaceFileSource = Literal[
    "record", "installed_file", "embedded_copy", "stand_in", "none"
]

# GDI takes a face of this OS/2 weight or more as bold (the bold stand-in).
_BOLD_WEIGHT = 600
_STANDINS = Path(__file__).parent / "data" / "fonts" / "croscore"
# The whole words that make a family's name monospaced (pcb_stand_in_class).
_MONOSPACED_WORDS = frozenset(
    {"mono", "monospace", "monospaced", "courier", "consolas"}
)
_STYLES = {
    (False, False): "Regular",
    (True, False): "Bold",
    (False, True): "Italic",
    (True, True): "BoldItalic",
}
# An empty VDMX table (version 0, no ratios): GDI fits its em to the cell of
# a face with one, and only its presence counts.
_EMPTY_VDMX = bytes(6)


@dataclass(frozen=True)
class WindowsCell:
    """A listed Windows face's cell (Rust ``WindowsCell``): its units per em,
    win ascent and descent, and whether it has a VDMX table."""

    units_per_em: int
    win_ascent: int
    win_descent: int
    vdmx: bool


@dataclass(frozen=True)
class FaceFile:
    """The file a face's glyphs are read from, and why (Rust ``FaceFile``).

    ``drawn_from`` is ``record`` (a registered record's copy), ``installed_file``
    (the face's installed file), ``embedded_copy`` (the board's copy of an
    installed face, healed by ``healed_shift`` bytes where it is a collection
    face copy), ``stand_in`` (the bundled ``stand_in``, ``metric_compatible``
    or a class stand-in) or ``none`` (no file reads). ``path`` is the file
    drawn and ``face_index`` its face; ``record`` the board's record read;
    ``variation`` the named instance drawn (16.16 Fixed axis values);
    ``cell``, ``weight`` and
    ``italic`` the Windows face's, which a stand-in is drawn at and simulated
    as."""

    drawn_from: FaceFileSource
    path: str | None = None
    face_index: int = 0
    record: int | None = None
    stand_in: str | None = None
    metric_compatible: bool = False
    healed_shift: int = 0
    variation: Mapping[str, int] | None = None
    cell: WindowsCell | None = None
    weight: int | None = None
    italic: bool | None = None


def record_face_file(index: int, record: EmbeddedFontRecord) -> FaceFile:
    """A registered record's copy (healed only under the opt-in policy, which
    can draw a copy Windows would refuse)."""
    return FaceFile(
        "record", record.path, record=index, healed_shift=record.collection_shift
    )


def installed_face_file(
    face: InstalledTrueTypeFace, records: Sequence[EmbeddedFontRecord] = ()
) -> FaceFile:
    """The file an installed face's glyphs are read from (Rust
    ``face_file``), the first that reads of: the face's installed file (a
    collection's face and a variable font's named instance drawn as
    themselves); its metric-compatible stand-in; the board's copy with the
    face's full name, healed where it is a collection face copy; its class
    stand-in (the listed one, else ``pcb_stand_in_class``); else none."""

    style = {"weight": face.weight, "italic": face.italic}
    installed = face.installed_file()
    if installed is not None:
        instance = (
            _instance_path(
                installed.path,
                installed.face_index,
                tuple(sorted(installed.variation.items())),
            )
            if installed.variation
            else None
        )
        if instance is not None:
            return FaceFile(
                "installed_file", instance, variation=installed.variation, **style
            )
        return FaceFile(
            "installed_file", installed.path, face_index=installed.face_index, **style
        )
    cell = _listed_cell(face)
    if face.stand_in is not None and face.metric_compatible:
        drawn = _stand_in(face.stand_in, face.weight, face.italic, cell)
        if drawn is not None:
            return FaceFile(
                "stand_in",
                drawn,
                stand_in=face.stand_in,
                metric_compatible=True,
                cell=cell,
                **style,
            )
    wanted = face.full_name.strip().lower()
    for index, record in enumerate(records):
        if record.path is not None and record.full_name.strip().lower() == wanted:
            return FaceFile(
                "embedded_copy",
                record.path,
                record=index,
                healed_shift=record.collection_shift,
                **style,
            )
    stand_in = (
        face.stand_in
        if face.stand_in is not None and not face.metric_compatible
        else pcb_stand_in_class(face.family)
    )
    drawn = _stand_in(stand_in, face.weight, face.italic, cell)
    if drawn is not None:
        return FaceFile("stand_in", drawn, stand_in=stand_in, cell=cell, **style)
    return FaceFile("none", **style)


def arial_face_file(
    installed_fonts: InstalledFonts | None, bold: bool, italic: bool
) -> FaceFile:
    """The file of Windows' default face, Arial in the request's style: the
    list's Arial face GDI maps the request to (the standard list's, where
    the list has no Arial), drawn from its installed file, else Arimo at
    Arial's cell."""
    from ._altium_font_mapping import EmbeddedFontResolver
    from .altium_installed_fonts import InstalledFonts

    for fonts in (installed_fonts, InstalledFonts.standard_windows()):
        if fonts is None:
            continue
        face = EmbeddedFontResolver((), installed_fonts=fonts).installed_face(
            "Arial", bold, italic, "altium"
        )
        if face is not None:
            return installed_face_file(face)
    return FaceFile("none")


def pcb_stand_in_class(family: str) -> str:
    """The bundled stand-in of a face the standard list does not name, by its
    family's name (Rust ``pcb_stand_in_class``): Cousine for a monospaced
    name, Arimo for a sans name, Tinos for a serif one, else Arimo. A
    monospaced name has a whole word Mono, Monospace(d), Courier or Consolas,
    or Code after the family's first word (Cascadia Code, Fira Code; not
    "Code 128", a barcode font, nor "Arial Unicode MS"). "Sans" is tested
    before "serif", so "Microsoft Sans Serif" is sans (the schematic
    renderer's ``_font_category`` tests serif first)."""
    words = family.lower().split()
    key = " ".join(words)
    if any(word in _MONOSPACED_WORDS for word in words) or "code" in words[1:]:
        return "Cousine"
    if "sans" in key:
        return "Arimo"
    if any(word in key for word in ("times", "serif", "georgia", "roman")):
        return "Tinos"
    return "Arimo"


def face_advances_differ(
    first: str, second: str, *, first_index: int = 0, second_index: int = 0
) -> bool:
    """Whether two font files' faces have other advance widths (Rust
    ``face_advances_differ``): for any character both map in a cmap subtable
    of the same platform and encoding, the advances differ at a common em
    (each advance times the other face's units per em, compared as
    integers). False where either face cannot be read."""
    from fontTools.ttLib import TTFont

    try:
        faces = (
            TTFont(first, fontNumber=first_index, lazy=True),
            TTFont(second, fontNumber=second_index, lazy=True),
        )
        return _advances_differ(*faces)
    # fontTools rejects a damaged face in its own way; it then has no
    # advances to compare.
    except Exception:
        return False


def _advances_differ(first: TTFont, second: TTFont) -> bool:
    first_em = int(getattr(first["head"], "unitsPerEm"))
    second_em = int(getattr(second["head"], "unitsPerEm"))
    first_advances = first["hmtx"].metrics
    second_advances = second["hmtx"].metrics
    for table in first["cmap"].tables:
        other = second["cmap"].getcmap(table.platformID, table.platEncID)
        if other is None:
            continue
        for code, glyph in table.cmap.items():
            theirs = other.cmap.get(code)
            if theirs is None:
                continue
            mine = first_advances.get(glyph)
            their = second_advances.get(theirs)
            if mine is None or their is None:
                continue
            if int(mine[0]) * second_em != int(their[0]) * first_em:
                return True
    return False


def _listed_cell(face: InstalledTrueTypeFace) -> WindowsCell | None:
    if face.units_per_em is None or face.win_ascent is None or face.win_descent is None:
        return None
    return WindowsCell(face.units_per_em, face.win_ascent, face.win_descent, face.vdmx)


def _stand_in(
    stand_in: str, weight: int, italic: bool, cell: WindowsCell | None
) -> str | None:
    """The bundled stand-in in the Windows face's own style (bold for a
    weight of 600 or more, italic for an italic face), drawn at the Windows
    face's cell and simulated as its weight and italic (``_drawn_at``)."""
    style = _STYLES[(weight >= _BOLD_WEIGHT, italic)]
    path = _STANDINS / stand_in.lower() / f"{stand_in}-{style}.ttf"
    if not path.is_file():
        return None
    return _drawn_at(str(path), cell, weight, italic)


@lru_cache(maxsize=256)
def _drawn_at(
    path: str, cell: WindowsCell | None, weight: int, italic: bool
) -> str | None:
    """A copy of a stand-in with the Windows face's cell and style (Rust
    ``drawn_at``): its OS/2 win ascent and descent the Windows face's,
    scaled to the stand-in's em; its OS/2 weight the face's and its italic
    bits (OS/2 fsSelection bit 0, head macStyle bit 1) the face's; a VDMX
    table where the face has one, none where it has none. Without a listed
    cell, only the style. None where the copy cannot be written."""
    from fontTools.ttLib import TTFont, newTable

    from .altium_installed_fonts import _process_copy

    # The head's times are kept, so the same stand-in and cell give the same
    # bytes, and so the same file name.
    font = TTFont(path, recalcTimestamp=False)
    os2 = font["OS/2"]
    head = font["head"]
    if cell is not None:
        upem = int(head.unitsPerEm)
        # Rounded half up, as Rust's drawn_at.
        em = cell.units_per_em
        os2.usWinAscent = (cell.win_ascent * upem * 2 + em) // (2 * em)
        os2.usWinDescent = (cell.win_descent * upem * 2 + em) // (2 * em)
        if cell.vdmx and "VDMX" not in font:
            vdmx = newTable("VDMX")
            vdmx.decompile(_EMPTY_VDMX, font)
            font["VDMX"] = vdmx
        elif not cell.vdmx and "VDMX" in font:
            del font["VDMX"]
    os2.usWeightClass = weight
    os2.fsSelection = (int(os2.fsSelection) & ~1) | int(italic)
    head.macStyle = (int(head.macStyle) & ~2) | (2 if italic else 0)
    data = io.BytesIO()
    font.save(data)
    try:
        return _process_copy(data.getvalue(), "ttf")
    # A copy that cannot be written leaves the face to its next file.
    except OSError as error:
        log.warning("No copy of the stand-in %s: %s", path, error)
        return None


@lru_cache(maxsize=64)
def _instance_path(
    path: str, face_index: int, variation: tuple[tuple[str, int], ...]
) -> str | None:
    """A static copy of a variable font's face at a named instance's axis
    values, as fontTools' instancer makes it (its OS/2 weight the
    instance's), the instance GDI draws; None, with a warning, where it
    cannot be made (the variable font is then drawn at its default). Where
    the instancer cannot vary the font's GPOS (Segoe UI Variable's device
    deltas name variation indices its store lacks), the copy has no GPOS,
    which the drawing does not read: its advances are GDI's."""
    from fontTools.ttLib import TTFont

    from .altium_installed_fonts import _process_copy

    axes = {tag: value / 65536 for tag, value in variation}
    try:
        static = _instantiated(TTFont(path, fontNumber=face_index), axes)
        if static is None:
            font = TTFont(path, fontNumber=face_index)
            del font["GPOS"]
            static = _instantiated(font, axes)
        if static is None:
            log.warning("No instance %s of %s", dict(variation), path)
            return None
        data = io.BytesIO()
        # The head's times are kept: the same instance gives the same bytes.
        static.recalcTimestamp = False
        static.save(data)
        return _process_copy(data.getvalue(), "ttf")
    # A font file that cannot be read or copied leaves the face drawn from
    # the variable font itself.
    except (OSError, KeyError) as error:
        log.warning("No instance %s of %s: %s", dict(variation), path, error)
        return None


def _instantiated(font: TTFont, axes: dict[str, float]) -> TTFont | None:
    """fontTools' static instance of a font at these axis values; None where
    the instancer fails on the font in its own way."""
    from fontTools.varLib import instancer

    try:
        return instancer.instantiateVariableFont(font, axes)
    # The instancer fails on some fonts' tables in its own ways.
    except Exception:
        return None
