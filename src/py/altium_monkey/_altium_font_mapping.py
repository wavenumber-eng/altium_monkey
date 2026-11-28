"""Which face a TrueType Text draws from on a board that embeds fonts: the
record of the board's embedded fonts, the installed font, or Altium's default
font where Altium replaces the font (Rust
``altium_monkey_text::truetype_text::EmbeddedFontResolver``).

Altium 26.10.1.6 keeps TrueType fonts in a cache, whose entries are the
board's embedded font records and the fonts its Texts look up (the fonts
notes). It registers a record's copy with GDI (AddFontMemResourceEx)
only when neither the cache nor an installed TrueType face answers the
record; a Text's font is the cache's answer, or an installed TrueType face of
the Text's style or of a one-face family, or else its substitution font,
Arial; GDI's
font mapper then draws the family's face nearest the Text's weight, then of
its italic, among the registered and installed faces, and simulates the bold
or italic it lacks. The cache lives for the Altium session; this models a
fresh one per board.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from .altium_installed_fonts import (
    InstalledFonts,
    InstalledTrueTypeFace,
    _file_faces,
    family_key,
)
from .altium_text_to_polygon import (
    AltiumFontAnswer,
    FontPolicy,
    _FONT_MAP,
    _checked_font_policy,
    _ttfont_is_italic,
)

if TYPE_CHECKING:
    from fontTools.ttLib import TTFont

# The charset a Text asks Altium for: Windows' DEFAULT_CHARSET. Altium
# compares a Text's charset with a record's; the
# readers find none saved in Texts6, and every embedded font record of the
# corpus saves 1.
_TEXT_CHARSET = 1
# The font Altium puts in place of one it replaces: its PCB Editor
# preferences' Substitution font, Arial by default. Altium Monkey always uses
# Arial; there is no option.
_DEFAULT_FONT = "Arial"


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _GdiFaceStyle:
    """The weight and italic GDI's font mapper matches a face by: its OS/2
    usWeightClass, else 700 when head macStyle marks it bold and 400
    otherwise, and whether GDI takes it as italic (_ttfont_is_italic)."""

    weight: int
    italic: bool


def _ttfont_face_style(font: TTFont) -> _GdiFaceStyle:
    if "OS/2" in font:
        weight = int(getattr(font["OS/2"], "usWeightClass", 0))
    else:
        weight = 700 if int(getattr(font["head"], "macStyle", 0)) & 1 else 400
    return _GdiFaceStyle(weight=weight, italic=_ttfont_is_italic(font))


@lru_cache(maxsize=256)
def _path_face_style(path: str, font_name: str) -> _GdiFaceStyle | None:
    """The _GdiFaceStyle of the face of ``font_name`` in a font file, or None
    when it cannot be read."""
    from io import BytesIO

    from fontTools.ttLib import TTFont

    from .altium_font_resolver import _font_face_offsets, font_collection_face_offset

    try:
        data = Path(path).read_bytes()
        offset = font_collection_face_offset(data, font_name)
        index = _font_face_offsets(data).index(offset)
        return _ttfont_face_style(TTFont(BytesIO(data), lazy=True, fontNumber=index))
    # A face that cannot be read has no style, as ttf-parser's has none.
    except Exception:
        return None


def _gdi_mapped_face(
    faces: Sequence[_GdiFaceStyle], bold: bool, italic: bool
) -> int | None:
    """Which of a family's faces GDI's font mapper draws a request of ``bold``
    (weight 700, else 400) and ``italic`` from: the face nearest the
    requested weight, then one whose italic matches, then the first (the
    earlier registered); None for no face. GDI replays of renamed faces
    registered with AddFontMemResourceEx, weights 300 to 800, upright and
    italic."""
    weight = 700 if bold else 400
    ranked = sorted(
        range(len(faces)),
        key=lambda index: (
            abs(faces[index].weight - weight),
            faces[index].italic != italic,
            index,
        ),
    )
    return ranked[0] if ranked else None


@dataclass(frozen=True)
class EmbeddedFontRecord:
    """One record of a board's embedded fonts (``EmbeddedFonts6``) as saved,
    with its copy as the view draws it (Rust ``EmbeddedFontRecord``).

    ``full_name``, ``family`` and ``style_name`` are the record's saved
    names; ``bold`` and ``italic`` its saved bytes; ``charset`` its saved
    Windows charset. ``path`` is the file the renderer draws the copy from,
    healed when it is a face copied out of a TrueType collection with the
    collection's offsets, or None when it cannot be read either way;
    ``collection_shift`` how many bytes earlier the healed copy's tables are
    read, 0 for a copy read as saved. ``from_saved`` makes one from a
    record's saved fields and payload, healing the copy."""

    full_name: str
    family: str
    style_name: str
    bold: bool
    italic: bool
    charset: int = _TEXT_CHARSET
    path: str | None = None
    collection_shift: int = 0

    @classmethod
    def from_saved(
        cls,
        full_name: str,
        family: str,
        style_name: str,
        bold: bool,
        italic: bool,
        charset: int,
        payload: bytes,
    ) -> EmbeddedFontRecord:
        """A record as a board saves it, with its decompressed payload (empty
        for a payload that does not decompress): a face copied out of a
        TrueType collection with the collection's offsets is healed
        (``collection_face_copy_shift``), and the copy is written to this
        process's font folder, which the renderer reads
        (``altium_installed_fonts._process_copy``: named by its SHA-256,
        written atomically, removed at exit). A copy that is not readable
        (``_face_parses``: its face does not parse or it has no glyf or CFF
        outlines), healed or not, keeps no file: it is a copy Windows
        refuses."""
        from .altium_embedded_font_helpers import (
            collection_face_copy_shift,
            rebased_face_copy,
        )
        from .altium_installed_fonts import _process_copy

        shift = collection_face_copy_shift(payload)
        copy = None if shift is None else rebased_face_copy(payload, shift)
        path = None
        if copy is not None and _face_parses(copy):
            try:
                path = _process_copy(copy, "ttf")
            # A copy that cannot be written has no file to draw, with a warning.
            except OSError as error:
                log.warning("No copy of the embedded font %r: %s", full_name, error)
        return cls(
            full_name=full_name,
            family=family,
            style_name=style_name,
            bold=bold,
            italic=italic,
            charset=charset,
            path=path,
            collection_shift=shift or 0,
        )

    def style(self) -> tuple[bool, bool]:
        """The bold and italic Altium reads the record as: its saved byte, or
        its saved style name holding "Bold" or "Italic" (case-sensitive). A
        record "SNES Italic" that saves no style and both bytes clear is
        regular; one "Roboto Black" saved "Regular" with the bold byte set is
        bold."""
        return (
            self.bold or "Bold" in self.style_name,
            self.italic or "Italic" in self.style_name,
        )

    @property
    def gdi_takes_copy(self) -> bool:
        """Whether GDI takes the copy as saved: readable without a heal (a
        replay on the reference machine returns no handle for a collection
        face copy as saved, and one for it rebased)."""
        return self.path is not None and self.collection_shift == 0

    def altium_full_name(self) -> str:
        """The full name Altium keeps (Rust
        ``EmbeddedFontRecord::altium_full_name``): the text after a
        "DEFAULT:" prefix, cut at its first NUL ("Arial\\0T:Arial" is
        "Arial")."""
        name = self.full_name
        at = name.find("DEFAULT:")
        if at >= 0:
            name = name[at + len("DEFAULT:") :]
        return name.split("\x00", 1)[0]

    def _family_key(self) -> str:
        """The family a Text's family is matched with: trimmed, lowercase."""
        return self.family.strip().lower()


def _face_parses(data: bytes) -> bool:
    """Whether a copy is readable (Rust ``face_parses``, ttf-parser's
    reading): its first face parses, its head, hhea and maxp tables read
    with at least one glyph, and it has outlines within the copy: glyf with
    a loca of the head's format (ttf-parser reads as many offsets as the
    loca holds, up to the glyph count plus one, so a short loca still reads,
    and refuses more than 65535), or a CFF table whose top dict gives its
    CharStrings. A copy with only CFF2 or bitmap outlines is not."""
    import io

    from fontTools.ttLib import TTFont

    try:
        font = TTFont(io.BytesIO(data), lazy=True, fontNumber=0)
        head, _, maxp = (font[tag] for tag in ("head", "hhea", "maxp"))
        entries = font.reader.tables
    # fontTools rejects a damaged copy in its own way; any refusal counts.
    except Exception:
        return False
    if int(maxp.numGlyphs) == 0:
        return False

    def within(tag: str) -> bool:
        entry = entries.get(tag)
        return entry is not None and entry.offset + entry.length <= len(data)

    if within("glyf") and within("loca"):
        size = {0: 2, 1: 4}.get(int(head.indexToLocFormat))
        return size is not None and entries["loca"].length // size <= 0xFFFF
    return within("CFF ") and _cff_reads(font)


def _cff_reads(font: object) -> bool:
    """Whether a face's CFF table reads with its top dict's CharStrings."""
    try:
        top = font["CFF "].cff.topDictIndex[0]  # type: ignore[index]
        return len(top.CharStrings) > 0
    # fontTools rejects a damaged CFF table in its own way; any refusal counts.
    except Exception:
        return False


@dataclass
class _CacheEntry:
    """An entry of Altium's font cache: the full name, the family, bold and
    italic, the charset, whether the family has another TrueType face, and
    the AddFontMemResourceEx handle."""

    full_name: str
    family: str
    bold: bool
    italic: bool
    charset: int
    other_faces: bool = False
    registered: bool = False

    def is_(self, family: str, bold: bool, italic: bool, charset: int) -> bool:
        """Whether the entry is of this family, bold, italic and charset."""
        return self.family == family and (self.bold, self.italic, self.charset) == (
            bold,
            italic,
            charset,
        )

    def accepts(self, family: str, bold: bool, italic: bool, charset: int) -> bool:
        """Whether the cache's lookup answers a family and style
        with this entry: its full name holds the family, and its full name is
        the family with no other TrueType face seen; or another face was seen
        and the entry is of the request (``is_``); or none was, it is
        registered, and it is of the family in the request's style or
        regular. Names compare as Altium's do, with case."""
        if not family or family not in self.full_name:
            return False
        if self.other_faces:
            return self.is_(family, bold, italic, charset)
        return self.full_name == family or (
            self.registered
            and (
                self.is_(family, bold, italic, charset)
                or self.is_(family, False, False, charset)
            )
        )


_FontCache = tuple[list[_CacheEntry], list[bool]]


def _altium_font_cache(
    records: Sequence[EmbeddedFontRecord],
    installed: Callable[[str], Sequence[InstalledTrueTypeFace]],
) -> _FontCache:
    """Altium's font cache after it adds the records in order: a record
    whose full name the cache holds is passed over (a sorted lookup without
    case); otherwise an entry is added, and its copy registered unless the
    font is found: the cache answers the record's family and style, or an
    installed TrueType face of the family has the record's full name
    (EnumFontFamiliesExW, compared with case). GDI registers a copy read as
    saved, not a collection face copy healed to be read; a copy that cannot be
    read even healed is refused too, its entry holding its name and answering
    the cache unregistered."""

    cache: list[_CacheEntry] = []
    flags: list[bool] = []
    for record in records:
        full_name = record.altium_full_name()
        if any(entry.full_name.lower() == full_name.lower() for entry in cache):
            flags.append(False)
            continue
        entry = _new_entry(record, full_name, cache, installed)
        flags.append(entry.registered)
        cache.append(entry)
    return cache, flags


def _new_entry(
    record: EmbeddedFontRecord,
    full_name: str,
    cached: Sequence[_CacheEntry],
    installed: Callable[[str], Sequence[InstalledTrueTypeFace]],
) -> _CacheEntry:
    """A record's new cache entry, registered unless Altium finds the font
    among the ``cached`` entries or the installed faces."""

    bold, italic = record.style()
    entry = _CacheEntry(full_name, record.family, bold, italic, record.charset)
    if any(c.accepts(record.family, bold, italic, record.charset) for c in cached):
        return entry
    faces = installed(record.family)
    entry.other_faces = any(face.full_name != full_name for face in faces)
    entry.registered = record.gdi_takes_copy and all(
        face.full_name != full_name for face in faces
    )
    return entry


@dataclass(frozen=True)
class EmbeddedFontChoice:
    """What a TrueType Text draws from (Rust ``EmbeddedFontChoice``;
    EmbeddedFontResolver.choose): the board's record of ``index``
    (``record``), the installed font of the family (``installed``), Altium's
    substitution font, Arial, in the Text's style where Altium replaces the
    font for ``replacement`` (``replaced``), or Windows' default face, Arial,
    where Altium's cache accepts the family by a record Windows refused and
    no face of it is installed (``default_face``)."""

    kind: Literal["record", "installed", "replaced", "default_face"]
    index: int | None = None
    replacement: AltiumFontAnswer | None = None


# The font Altium puts in place of one it replaces: its PCB Editor
# preferences' Substitution font, Arial by default. Altium Monkey always uses
# Arial; there is no option.
_SUBSTITUTION_FONT = "Arial"
_INSTALLED = EmbeddedFontChoice("installed")
_DEFAULT_FACE = EmbeddedFontChoice("default_face")


@dataclass(frozen=True)
class EmbeddedFontResolver:
    """The face of a board's embedded fonts a TrueType Text draws from,
    under a font policy, and where Altium replaces the Text's font (Rust
    ``EmbeddedFontResolver``). Its installed fonts are ``installed_fonts``,
    ``InstalledFonts.this_machine()`` when none is given; a font alias the
    caller registered (register_font_alias) is an installed face of its
    family too. The policy is each question's own (``choose``). Read-only:
    its answers are computed once.

    Calling it gives the file of the record a Text reads (``face``), the
    font resolver contract (``FontPathResolver``).
    """

    records: tuple[EmbeddedFontRecord, ...] = ()
    installed_fonts: InstalledFonts | None = None
    _styles: tuple[_GdiFaceStyle, ...] = field(init=False, repr=False, compare=False)
    _font_cache_memo: list[_FontCache] = field(init=False, repr=False, compare=False)
    _choices: dict[tuple[str, bool, bool, str], EmbeddedFontChoice] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        object.__setattr__(self, "records", tuple(self.records))
        object.__setattr__(
            self, "_styles", tuple(_record_style(record) for record in self.records)
        )
        object.__setattr__(self, "_font_cache_memo", [])
        object.__setattr__(self, "_choices", {})

    def face(self, family: str, bold: bool, italic: bool) -> int | None:
        """The record a Text of this family and style reads, for notes about
        its copy: the record of its style (``EmbeddedFontRecord.style``),
        else the one GDI's font mapper draws the style from among the
        family's records."""
        records = self._family_records(family)
        own = next(
            (i for i in records if self.records[i].style() == (bold, italic)), None
        )
        return own if own is not None else self._mapped(records, bold, italic, ())

    def choose(
        self, family: str, bold: bool, italic: bool, policy: FontPolicy = "altium"
    ) -> EmbeddedFontChoice:
        """What a Text of this family and style draws from under ``policy``.

        ``"altium"``, Altium's rule: Altium's substitution font, Arial, in
        place of a font Altium replaces (no entry of Altium's cache answers
        the Text, and no installed TrueType face of its style, nor of a
        one-face family, does; the substitution font and a registered font
        alias are kept); else GDI's font mapper's choice among the family's
        records Altium registers and its installed faces; else Windows'
        default face.

        ``"embedded_first"``, opt-in and not Altium's: the readable record of
        the Text's style (``EmbeddedFontRecord.style``); else the readable
        record GDI's font mapper picks among the family's; else, for a family
        with no readable record, Altium's rule."""
        policy = _checked_font_policy(policy)
        request = (family, bold, italic, policy)
        choice = self._choices.get(request)
        if choice is None:
            choice = (
                self._choose_embedded_first(family, bold, italic)
                if policy == "embedded_first"
                else self._choose_altium(family, bold, italic)
            )
            self._choices[request] = choice
        return choice

    def drawn(
        self, family: str, bold: bool, italic: bool, policy: FontPolicy = "altium"
    ) -> EmbeddedFontChoice:
        """What a Text of this family and style is drawn from under
        ``policy`` (Rust ``EmbeddedFontResolver::drawn``): ``choose``'s
        answer, except that a font Altium replaces is drawn as an Arial
        request in the Text's style, mapped by Altium's rule as any Arial
        Text is (``record``, ``installed`` or ``default_face``): Altium's
        replacement makes the same font request a Text in Arial makes."""
        picked = self.choose(family, bold, italic, policy)
        if picked.kind != "replaced":
            return picked
        return self.choose(_SUBSTITUTION_FONT, bold, italic, "altium")

    def installed_face(
        self, family: str, bold: bool, italic: bool, policy: FontPolicy = "altium"
    ) -> InstalledTrueTypeFace | None:
        """The installed face a Text of this family and style draws from
        under ``policy``, where it draws one (``choose`` gives
        ``installed``): the face GDI's font mapper chooses among the family's
        registered records and installed faces."""
        if self.choose(family, bold, italic, policy).kind != "installed":
            return None
        faces = self._installed(family)
        styles = [self._styles[i] for i in self._registered(family)]
        styles += [_GdiFaceStyle(face.weight, face.italic) for face in faces]
        chosen = _gdi_mapped_face(styles, bold, italic)
        offset = len(styles) - len(faces)
        if chosen is None or chosen < offset:
            return None
        return faces[chosen - offset]

    def registered_records(self, family: str) -> tuple[int, ...]:
        """The records of a family Altium registers with Windows, in record
        order (Rust ``EmbeddedFontResolver::registered_records``): those of
        the family its font cache adds and neither the cache nor an
        installed TrueType face of the record's full name answers, whose
        copy Windows takes."""
        return self._registered(family)

    def __call__(self, font_name: str, bold: bool, italic: bool) -> str | None:
        index = self.face(font_name, bold, italic)
        return None if index is None else self.records[index].path

    def _installed(self, family: str) -> tuple[InstalledTrueTypeFace, ...]:
        """The family's installed TrueType faces: the list's, then a
        registered font alias's file as a face of the family."""
        installed = self.installed_fonts or _THIS_MACHINE()
        faces = installed.faces(family)
        alias = _FONT_MAP.get(" ".join(family.strip().strip("\"'").split()).lower())
        if alias is None:
            return faces
        known = {face.full_name.lower() for face in faces}
        added = tuple(
            replace(face, family=family)
            for face in _file_faces(alias)
            if face.full_name.lower() not in known
        )
        return (*faces, *added)

    def _choose_embedded_first(
        self, family: str, bold: bool, italic: bool
    ) -> EmbeddedFontChoice:
        readable = tuple(
            i for i in self._family_records(family) if self.records[i].path is not None
        )
        own = next(
            (i for i in readable if self.records[i].style() == (bold, italic)), None
        )
        index = own if own is not None else self._mapped(readable, bold, italic, ())
        if index is not None:
            return EmbeddedFontChoice("record", index)
        return self._choose_altium(family, bold, italic)

    def _choose_altium(
        self, family: str, bold: bool, italic: bool
    ) -> EmbeddedFontChoice:
        replacement = self._replacement(family, bold, italic)
        if replacement is not None:
            return EmbeddedFontChoice("replaced", replacement=replacement)
        installed = tuple(
            _GdiFaceStyle(face.weight, face.italic) for face in self._installed(family)
        )
        index = self._mapped(self._registered(family), bold, italic, installed)
        if index is not None:
            return EmbeddedFontChoice("record", index)
        return _INSTALLED if installed else _DEFAULT_FACE

    def _replacement(
        self, family: str, bold: bool, italic: bool
    ) -> AltiumFontAnswer | None:
        """Why Altium replaces a Text's font with its substitution font, or None
        where it does not: an entry of Altium's cache answers the Text, or an
        installed TrueType face of its style or of a one-face family does;
        the substitution font itself is kept."""
        cache, _ = self._cache()
        if any(entry.accepts(family, bold, italic, _TEXT_CHARSET) for entry in cache):
            return None
        faces = self._installed(family)
        if _installed_answers(faces, bold, italic) or _kept_font(family):
            return None
        if faces:
            return AltiumFontAnswer.STYLE_NOT_INSTALLED
        key = family.strip().lower()
        if any(record._family_key() == key for record in self.records):
            return AltiumFontAnswer.STYLE_NOT_EMBEDDED
        return AltiumFontAnswer.NOT_FOUND

    def _cache(self) -> _FontCache:
        """Altium's font cache for the records and which are registered,
        built once."""
        if not self._font_cache_memo:
            self._font_cache_memo.append(
                _altium_font_cache(self.records, self._installed)
            )
        return self._font_cache_memo[0]

    def _registered(self, family: str) -> tuple[int, ...]:
        """The family's registered records, in record order."""
        _, flags = self._cache()
        return tuple(i for i in self._family_records(family) if flags[i])

    def _family_records(self, family: str) -> tuple[int, ...]:
        """The records of a family, in record order."""
        key = family.strip().lower()
        return tuple(
            index
            for index, record in enumerate(self.records)
            if record._family_key() == key
        )

    def _mapped(
        self,
        candidates: tuple[int, ...],
        bold: bool,
        italic: bool,
        others: tuple[_GdiFaceStyle, ...],
    ) -> int | None:
        """The record GDI's font mapper draws a style from among these and,
        after them, these other faces; None when one of the others is drawn,
        or no face."""
        styles = [self._styles[i] for i in candidates] + list(others)
        chosen = _gdi_mapped_face(styles, bold, italic)
        if chosen is None or chosen >= len(candidates):
            return None
        return candidates[chosen]


def _installed_answers(
    faces: Sequence[InstalledTrueTypeFace], bold: bool, italic: bool
) -> bool:
    """Whether a family's installed TrueType faces answer a Text: one has its
    weight (700 or more for bold) and italic, or the family has one face."""
    return len(faces) == 1 or any(
        (face.weight >= 700, face.italic) == (bold, italic) for face in faces
    )


def _kept_font(family: str) -> bool:
    """Whether Altium keeps a font it does not find: its substitution font,
    Arial, is never replaced."""
    return family_key(family) == _DEFAULT_FONT.lower()


@lru_cache(maxsize=1)
def _THIS_MACHINE() -> InstalledFonts:
    """This machine's installed fonts, read once."""
    return InstalledFonts.this_machine()


def _record_style(record: EmbeddedFontRecord) -> _GdiFaceStyle:
    """The style GDI's font mapper matches a record's copy by, the record's
    own style for a copy that cannot be read."""
    style = (
        None if record.path is None else _path_face_style(record.path, record.family)
    )
    if style is not None:
        return style
    bold, italic = record.style()
    return _GdiFaceStyle(weight=700 if bold else 400, italic=italic)
