"""The font report of a board's TrueType text, and the font diagnostic
catalog (Rust ``altium_monkey_fab::geometry::placed`` font types and
``altium_monkey_fab::font_report``).

One entry per font and style a board's TrueType Texts and barcode captions
use (``PcbFontUse``): what Altium draws, what is drawn here and from which
file, and the entry's code, severity, message and advice, which are derived
from its fields. ``font_use`` builds an entry from a board's
``EmbeddedFontResolver``; ``font_report`` gathers the entries with the
installed-font list they were judged by. ``fonts_end_diagnostic``,
``copy_unreadable_diagnostic`` and ``text_without_ink_diagnostic`` give the
catalog's other rows.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeAlias, cast

from altium_monkey.altium_text_to_polygon import AltiumFontAnswer, FontPolicy

if TYPE_CHECKING:
    from altium_monkey._altium_font_mapping import (
        EmbeddedFontChoice,
        EmbeddedFontRecord,
        EmbeddedFontResolver,
    )
    from altium_monkey._face_files import FaceFile, FaceFileSource
    from altium_monkey.altium_embedded_files import EmbeddedFontsEnd
    from altium_monkey.altium_installed_fonts import (
        InstalledFonts,
        InstalledFontsKind,
        InstalledTrueTypeFace,
    )
    from altium_monkey.altium_text_to_polygon import GdiFontPlacement
    from altium_monkey.fab_view_contracts.generated import FabSeverity
from altium_monkey.fab.geometry.placed import PlacedPoint, FabSeverity, SourceRef

__all__ = [
    "PcbAltiumFont",
    "PcbFontCode",
    "PcbFontDiagnostic",
    "PcbFontReport",
    "PcbFontSource",
    "PcbFontUse",
    "PcbFontUses",
    "PcbInstalledFontList",
    "PcbFontPathKind",
    "copy_unreadable_diagnostic",
    "font_file_missing_diagnostic",
    "font_report",
    "font_use",
    "fonts_end_diagnostic",
    "text_without_ink_diagnostic",
]

JsonObject: TypeAlias = dict[str, object]

# Altium's answer for a font: a registered record of the board, an installed
# face, Arial in its place, or Windows' default face.
PcbAltiumFont = Literal["embedded", "installed", "replaced", "default_face"]
# Every code of the font diagnostic catalog.
PcbFontCode = Literal[
    "text_font_missing",
    "font_policy_differs",
    "font_replaced",
    "font_default_face",
    "font_not_embedded",
    "font_stand_in_approximate",
    "font_rule_unconfirmed",
    "font_embedded_copy_used",
    "font_stand_in",
    "font_drawn",
    "font_embedded_fonts_end",
    "font_embedded_copy_unreadable",
    "text_without_ink",
    "font_file_missing",
]
# A font file or a font folder given to a view.
PcbFontPathKind = Literal["file", "folder"]
_INFO_CODES = frozenset(
    {
        "font_policy_differs",
        "font_embedded_copy_used",
        "font_stand_in",
        "font_drawn",
        "text_without_ink",
    }
)
# The styles of a font, as Altium's check tells them apart (a face of weight
# 700 or more is bold), in the order the advice names them.
_STYLE_WORDS = {
    (False, False): "regular",
    (True, False): "bold",
    (False, True): "italic",
    (True, True): "bold italic",
}
# Windows' FontSubstitutes aliases the spec names; Altium does not count one
# as an installed font.
_FONT_ALIASES = frozenset({"helvetica", "times", "courier"})
# The height a font's GDI layout is asked at when the caller gives none: only
# its simulated bold and italic are read, which no height changes.
_LAYOUT_HEIGHT_UNITS = 100_000
# A stand-in's file is its bold one for a face of this OS/2 weight or more.
_BOLD_STAND_IN_WEIGHT = 600
_STAND_INS = Path(__file__).resolve().parents[1] / "data" / "fonts" / "croscore"
_STAND_IN_FILE_STYLES = {
    (False, False): "Regular",
    (True, False): "Bold",
    (False, True): "Italic",
    (True, True): "BoldItalic",
}


@dataclass(frozen=True)
class PcbFontSource:
    """A font's first Text, as Altium shows it (Rust ``FabFontSource``): its
    record (``source``, ``(collection, index)``), the designator of the
    component it belongs to (empty for a free Text) and its location in
    board nanometres."""

    source: SourceRef | None = None
    designator: str = ""
    location: PlacedPoint | None = None


@dataclass(frozen=True)
class PcbFontUses:
    """The Texts and barcode captions of one font and style (Rust
    ``FabFontUses``): how many; the display names of their layers, in the
    record order of each layer's first Text, then by name; and the first of
    them, the Text of the lowest record index."""

    texts: int
    layers: tuple[str, ...] = ()
    first_source: PcbFontSource | None = None


@dataclass(frozen=True)
class PcbFontDiagnostic:
    """One row of the font diagnostic catalog (Rust ``FabFontDiagnostic``):
    its code, severity, one-line message and advice, or none."""

    code: PcbFontCode
    severity: FabSeverity
    message: str
    advice: str | None = None


@dataclass(frozen=True)
class PcbFontUse:
    """One font and style a board's TrueType Texts and barcode captions use
    (Rust ``FabFontUse``): the font asked for (``family``, ``bold``,
    ``italic``); how many Texts use it, on which layers, and the first;
    Altium's answer (``altium``, ``replaced_reason``) and the face Altium
    draws (``altium_face``); the face drawn here under ``policy`` (``face``,
    ``record``, ``differs_from_altium``); whether that face is on the
    standard Windows list (``standard``), the board embeds a record of its
    full name (``embedded``) and that record has other advances
    (``embedded_copy_differs``); where its glyphs are read from
    (``drawn_from``, ``file``, ``stand_in``, ``stand_in_face``,
    ``metric_compatible``, ``healed_shift``); and GDI's simulation.

    ``embedded_faces`` (the full names of the board's records of the
    family), ``installed_styles`` (the family's installed styles, as
    Altium's check tells them apart), ``unconfirmed`` (the rule not yet
    checked against Altium that chooses or draws the face) and
    ``installed_cff`` (an installed OpenType PostScript face of the family,
    which Altium does not count: ``InstalledFonts.installed_cff_faces``, this
    machine's and the caller's files'; the standard and recorded lists hold
    TrueType faces only, so it is false for their own faces) complete the
    message. ``code``, ``severity``, ``message``, ``advice``
    and ``policy_reason`` are derived from these (the PCB font spec's font
    diagnostic catalog), and ``line()`` is the report's line."""

    family: str
    bold: bool
    italic: bool
    texts: int
    layers: tuple[str, ...]
    first_source: PcbFontSource | None
    altium: PcbAltiumFont
    replaced_reason: AltiumFontAnswer | None
    altium_face: str
    face: str
    record: int | None
    policy: FontPolicy
    differs_from_altium: bool
    standard: bool
    embedded: bool
    embedded_copy_differs: bool
    drawn_from: FaceFileSource
    file: str | None
    stand_in: str | None
    stand_in_face: str | None
    metric_compatible: bool
    healed_shift: int
    simulated_bold: bool
    simulated_italic: bool
    embedded_faces: tuple[str, ...] = ()
    installed_styles: tuple[str, ...] = ()
    unconfirmed: str | None = None
    installed_cff: bool = False
    # The face drawn is read from a font file or folder the caller gave
    # (InstalledFonts.gives_file).
    given_file: bool = False

    @property
    def code(self) -> PcbFontCode:
        """The entry's kind: the first catalog code that applies, in the
        spec's order."""
        if self.drawn_from == "none":
            return "text_font_missing"
        if self.policy == "embedded_first" and self.differs_from_altium:
            return "font_policy_differs"
        if self.altium in ("replaced", "default_face"):
            return "font_replaced" if self.altium == "replaced" else "font_default_face"
        return self._drawn_code()

    def _drawn_code(self) -> PcbFontCode:
        if self.drawn_from == "installed_file" and not (self.standard or self.embedded):
            return "font_not_embedded"
        if self.drawn_from == "stand_in" and not self.metric_compatible:
            return "font_stand_in_approximate"
        if self.unconfirmed is not None:
            return "font_rule_unconfirmed"
        if self.drawn_from == "embedded_copy":
            return "font_embedded_copy_used"
        if self.drawn_from == "stand_in":
            return "font_stand_in"
        return "font_drawn"

    @property
    def severity(self) -> FabSeverity:
        """``info``: nothing to do; ``warning``: the output differs from what
        the designer most likely saw, depends on the machine, is approximate
        or is drawn by a rule not yet checked; ``error``: content is
        missing."""
        return _severity(self.code)

    @property
    def message(self) -> str:
        """The entry's one plain line, as the catalog words it."""
        return f"{self._head()} {_BODIES[self.code](self)}"

    @property
    def advice(self) -> str | None:
        """What the user can do, or None when there is nothing to do."""
        return _ADVICE.get(self.code, _no_advice)(self)

    @property
    def policy_reason(self) -> str | None:
        """Under the embedded-first policy, where the face drawn is not the
        one Altium draws: what Altium draws instead, and why."""
        if self.policy != "embedded_first" or not self.differs_from_altium:
            return None
        return _ALTIUM_DRAWS[self.altium](self)

    def line(self) -> str:
        """The report's line: the message, then the advice."""
        advice = self.advice
        return self.message if advice is None else f"{self.message} {advice}"

    def _head(self) -> str:
        """``<font>, <n> texts (<layers>):``."""
        count = "1 text" if self.texts == 1 else f"{self.texts} texts"
        layers = f" ({', '.join(self.layers)})" if self.layers else ""
        return f"{self.font}, {count}{layers}:"

    @property
    def font(self) -> str:
        """The font asked for, as messages name it: the family, then its
        style (none for regular)."""
        return f"{self.family}{_style_suffix(self.bold, self.italic)}"

    def to_json(self) -> JsonObject:
        """The entry as JSON (the view's ``fonts()`` reads it): its fields,
        then its derived code, severity, message, advice and policy reason."""
        source = self.first_source
        return {
            "family": self.family,
            "bold": self.bold,
            "italic": self.italic,
            "texts": self.texts,
            "layers": list(self.layers),
            "first_source": None if source is None else _source_json(source),
            "altium": self.altium,
            "replaced_reason": (
                None if self.replaced_reason is None else self.replaced_reason.value
            ),
            "altium_face": self.altium_face,
            "face": self.face,
            "record": self.record,
            "policy": self.policy,
            "differs_from_altium": self.differs_from_altium,
            "standard": self.standard,
            "embedded": self.embedded,
            "embedded_copy_differs": self.embedded_copy_differs,
            "drawn_from": self.drawn_from,
            "file": self.file,
            "given_file": self.given_file,
            "stand_in": self.stand_in,
            "stand_in_face": self.stand_in_face,
            "metric_compatible": self.metric_compatible,
            "healed_shift": self.healed_shift,
            "simulated_bold": self.simulated_bold,
            "simulated_italic": self.simulated_italic,
            "embedded_faces": list(self.embedded_faces),
            "installed_styles": list(self.installed_styles),
            "unconfirmed": self.unconfirmed,
            "installed_cff": self.installed_cff,
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "advice": self.advice,
            "policy_reason": self.policy_reason,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, object]) -> PcbFontUse:
        """An entry from its JSON; the derived members are not read."""
        reason = data.get("replaced_reason")
        source = data.get("first_source")
        return cls(
            family=str(data["family"]),
            bold=bool(data["bold"]),
            italic=bool(data["italic"]),
            texts=int(cast(int, data["texts"])),
            layers=_strings(data.get("layers")),
            first_source=(
                None if source is None else _source_from(cast(JsonObject, source))
            ),
            altium=cast(PcbAltiumFont, str(data["altium"])),
            replaced_reason=None if reason is None else AltiumFontAnswer(reason),
            altium_face=str(data["altium_face"]),
            face=str(data["face"]),
            record=_optional_int(data.get("record")),
            policy=cast(FontPolicy, str(data.get("policy", "altium"))),
            differs_from_altium=bool(data.get("differs_from_altium", False)),
            standard=bool(data.get("standard", False)),
            embedded=bool(data.get("embedded", False)),
            embedded_copy_differs=bool(data.get("embedded_copy_differs", False)),
            drawn_from=cast("FaceFileSource", str(data["drawn_from"])),
            file=optional_text(data.get("file")),
            stand_in=optional_text(data.get("stand_in")),
            stand_in_face=optional_text(data.get("stand_in_face")),
            metric_compatible=bool(data.get("metric_compatible", False)),
            healed_shift=int(cast(int, data.get("healed_shift", 0))),
            simulated_bold=bool(data.get("simulated_bold", False)),
            simulated_italic=bool(data.get("simulated_italic", False)),
            embedded_faces=_strings(data.get("embedded_faces")),
            installed_styles=_strings(data.get("installed_styles")),
            unconfirmed=optional_text(data.get("unconfirmed")),
            installed_cff=bool(data.get("installed_cff", False)),
            given_file=bool(data.get("given_file", False)),
        )


@dataclass(frozen=True)
class PcbInstalledFontList:
    """The installed-font list a report was judged by (Rust
    ``FabInstalledFontList``): ``standard``, ``standard and this machine``
    or ``recorded``, with the font files and folders the caller added."""

    kind: InstalledFontsKind
    font_files: tuple[str, ...] = ()
    font_folders: tuple[str, ...] = ()

    def to_json(self) -> JsonObject:
        return {
            "kind": self.kind,
            "font_files": list(self.font_files),
            "font_folders": list(self.font_folders),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, object]) -> PcbInstalledFontList:
        return cls(
            cast("InstalledFontsKind", str(data["kind"])),
            _strings(data.get("font_files")),
            _strings(data.get("font_folders")),
        )


@dataclass(frozen=True)
class PcbFontReport:
    """A board's font report (Rust ``FabFontReport``): one entry per font
    and style its TrueType Texts and barcode captions use, in the record
    order of each font's first Text, and the installed-font list they were
    judged by."""

    entries: tuple[PcbFontUse, ...]
    installed_fonts: PcbInstalledFontList

    def lines(self) -> tuple[str, ...]:
        """One line per entry, in order (``PcbFontUse.line``)."""
        return tuple(entry.line() for entry in self.entries)

    def to_json(self) -> JsonObject:
        """The report as JSON, which the view's ``fonts()`` reads."""
        return {
            "installed_fonts": self.installed_fonts.to_json(),
            "entries": [entry.to_json() for entry in self.entries],
        }

    @classmethod
    def from_json(cls, data: Mapping[str, object]) -> PcbFontReport:
        entries = cast(list[JsonObject], data.get("entries") or [])
        return cls(
            tuple(PcbFontUse.from_json(entry) for entry in entries),
            PcbInstalledFontList.from_json(cast(JsonObject, data["installed_fonts"])),
        )


# The catalog's messages ------------------------------------------------------


def _severity(code: PcbFontCode) -> FabSeverity:
    if code == "text_font_missing":
        return "error"
    return "info" if code in _INFO_CODES else "warning"


def _arial(entry: PcbFontUse) -> str:
    """Arial in the entry's style, as Altium puts it in a font's place."""
    return f"Arial{_style_suffix(entry.bold, entry.italic)}"


def _style_word(entry: PcbFontUse) -> str:
    return _STYLE_WORDS[(entry.bold, entry.italic)]


def _style_suffix(bold: bool, italic: bool) -> str:
    word = _STYLE_WORDS[(bold, italic)]
    return "" if word == "regular" else f" {word}"


def _article(word: str) -> str:
    return "an" if word[:1] in "aeiou" else "a"


def _joined(names: Sequence[str], last: str) -> str:
    """``a``, ``a and b``, ``a, b and c`` (or with ``or``)."""
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} {last} {names[-1]}"


def _simulation(entry: PcbFontUse, words: tuple[str, str, str]) -> str:
    """The simulation drawn, in one of two wordings: bold alone, italic
    alone, both; empty for none."""
    bold, italic, both = words
    if entry.simulated_bold and entry.simulated_italic:
        return both
    if entry.simulated_bold:
        return bold
    return italic if entry.simulated_italic else ""


def _replaced_reason(entry: PcbFontUse) -> str:
    """Why Altium replaces the font, as ``font_replaced`` says it."""
    family = entry.family
    if entry.replaced_reason == AltiumFontAnswer.STYLE_NOT_INSTALLED:
        return _not_installed_reason(entry)
    if entry.replaced_reason == AltiumFontAnswer.STYLE_NOT_EMBEDDED:
        names = _joined(entry.embedded_faces, "and")
        return (
            f"the board embeds {family} only as {names}, which Altium does not "
            f"use for {_style_word(entry)} text, and {family} is not installed"
        )
    cff = " (an installed OpenType PostScript font does not count)"
    return (
        f"the board does not embed {family} and it is not installed"
        f"{cff if entry.installed_cff else ''}"
    )


def _not_installed_reason(entry: PcbFontUse) -> str:
    style = _style_word(entry)
    return f"{entry.family} is installed without {_article(style)} {style} face"


def _policy_replaced_reason(entry: PcbFontUse) -> str:
    """Why Altium replaces the font, as ``font_policy_differs`` says it."""
    if entry.replaced_reason == AltiumFontAnswer.STYLE_NOT_INSTALLED:
        return _not_installed_reason(entry)
    if entry.replaced_reason == AltiumFontAnswer.STYLE_NOT_EMBEDDED:
        names = _joined(entry.embedded_faces, "and")
        return f"the board embeds {entry.family} only as {names}"
    return f"the board does not embed {entry.family} and it is not installed"


def _missing(entry: PcbFontUse) -> str:
    return (
        f"no font file could be read for {entry.face}, not even Altium "
        "Monkey's own stand-in fonts, so these texts are not drawn."
    )


def _policy_differs(entry: PcbFontUse) -> str:
    simulated = _simulation(
        entry, (", emboldened", ", slanted", ", emboldened and slanted")
    )
    return (
        f"drawn from the board's embedded {entry.face}{simulated}, by the "
        f"embedded-first policy. {entry.policy_reason}."
    )


def _replaced(entry: PcbFontUse) -> str:
    unconfirmed = (
        ""
        if entry.unconfirmed is None
        else f" Not yet checked against Altium: {entry.unconfirmed}."
    )
    return (
        f"Altium replaces it with {_arial(entry)}, because "
        f"{_replaced_reason(entry)}. Drawn in {_arial(entry)}, as Altium "
        f"draws it.{unconfirmed}"
    )


def _default_face(entry: PcbFontUse) -> str:
    family = entry.family
    if not entry.embedded_faces:
        return (
            f"{family} is not installed and the board does not embed it, so "
            f"Windows draws its default face, {_arial(entry)}, as in Altium."
        )
    return (
        f"the board embeds {family} but Windows cannot use its copy, and "
        f"{family} is not installed, so Windows draws {_arial(entry)}, as in "
        "Altium."
    )


def _default_face_advice(entry: PcbFontUse) -> str:
    if not entry.embedded_faces:
        return "Install the font, or embed it in the board in Altium."
    return "Install the font, or re-embed it from an installed copy."


def _not_embedded(entry: PcbFontUse) -> str:
    drawn = (
        f"drawn from {entry.face} in the font file {Path(entry.file).name} "
        "given to the view"
        if entry.given_file and entry.file is not None
        else f"drawn from this machine's installed {entry.face}"
    )
    return (
        f"{drawn}. It is not a standard Windows font and the board does not "
        f"embed it, so Altium replaces it with {_arial(entry)} on a machine "
        "without it."
    )


def _stand_in_approximate(entry: PcbFontUse) -> str:
    return (
        f"drawn with {entry.stand_in_face} in place of {entry.face}, which "
        "this machine does not have. Text widths and shapes differ from "
        "Altium's."
    )


def _rule_unconfirmed(entry: PcbFontUse) -> str:
    return f"drawn by a rule not yet checked against Altium: {entry.unconfirmed}."


def _copy_used(entry: PcbFontUse) -> str:
    repaired = ", repaired" if entry.healed_shift else ""
    face = entry.face
    return (
        f"drawn from the board's embedded copy of {face}{repaired}, which "
        f"Altium draws from the installed {face}. This machine does not have "
        f"{face}."
    )


def _stand_in(entry: PcbFontUse) -> str:
    face = entry.face
    return (
        f"drawn with {entry.stand_in_face}, an open font with {face}'s "
        f"character widths, at {face}'s size. This machine does not have "
        f"{face}."
    )


def _drawn_body(entry: PcbFontUse) -> str:
    source = "the board's embedded" if entry.drawn_from == "record" else "the installed"
    simulated = _simulation(
        entry,
        (
            " with simulated bold",
            " with simulated italic",
            " with simulated bold and italic",
        ),
    )
    copy = (
        f" The board's own copy of {entry.face} has other character widths; a "
        f"machine without {entry.face} installed draws that copy."
        if entry.embedded_copy_differs
        else ""
    )
    return f"drawn from {source} {entry.face}{simulated}, as Altium draws it.{copy}"


_BODIES: dict[str, Callable[[PcbFontUse], str]] = {
    "text_font_missing": _missing,
    "font_policy_differs": _policy_differs,
    "font_replaced": _replaced,
    "font_default_face": _default_face,
    "font_not_embedded": _not_embedded,
    "font_stand_in_approximate": _stand_in_approximate,
    "font_rule_unconfirmed": _rule_unconfirmed,
    "font_embedded_copy_used": _copy_used,
    "font_stand_in": _stand_in,
    "font_drawn": _drawn_body,
}


def _no_advice(entry: PcbFontUse) -> str | None:
    return None


def _replaced_advice(entry: PcbFontUse) -> str:
    if entry.replaced_reason == AltiumFontAnswer.STYLE_NOT_INSTALLED:
        styles = _joined(entry.installed_styles, "or")
        if not styles:
            return "Give the texts a style the font has."
        return f"To keep {entry.family}, make these texts {styles}."
    if entry.replaced_reason == AltiumFontAnswer.STYLE_NOT_EMBEDDED:
        return "Embed the font in that style, or change the style."
    return "Embed the font in the board in Altium, on a machine that has it."


_STAND_IN_ADVICE = (
    "Run on Windows with the face installed, or name its file (font_files=, "
    "Cruncher --font-file or the fab configuration's fonts.files); embedding "
    "the font in Altium also lets Altium Monkey draw the board's copy."
)
_ADVICE: dict[str, Callable[[PcbFontUse], str | None]] = {
    "text_font_missing": lambda entry: "Reinstall altium-monkey.",
    "font_replaced": _replaced_advice,
    "font_default_face": _default_face_advice,
    "font_not_embedded": lambda entry: "Embed the font in the board in Altium.",
    "font_stand_in_approximate": lambda entry: _STAND_IN_ADVICE,
}


def _altium_installed(entry: PcbFontUse) -> str:
    return f"Altium draws the installed {entry.altium_face}"


def _altium_embedded(entry: PcbFontUse) -> str:
    return f"Altium draws the board's embedded {entry.altium_face}"


def _altium_replaced(entry: PcbFontUse) -> str:
    return (
        f"Altium replaces it with {_arial(entry)}, because "
        f"{_policy_replaced_reason(entry)}"
    )


def _altium_default_face(entry: PcbFontUse) -> str:
    family = entry.family
    return (
        f"Altium draws {_arial(entry)}, Windows' default face, because Windows "
        f"cannot use the board's copy of {family} and {family} is not installed"
    )


_ALTIUM_DRAWS: dict[str, Callable[[PcbFontUse], str]] = {
    "installed": _altium_installed,
    "embedded": _altium_embedded,
    "replaced": _altium_replaced,
    "default_face": _altium_default_face,
}


# The catalog's rows of a board and of a record -------------------------------

_FONTS_END_ADVICE = "Re-embed the fonts in Altium from installed copies."
_END_WHY: dict[str, str] = {
    "corrupt_zlib_header": "whose payload has a corrupt or preset-dictionary zlib header",
    "payload_does_not_inflate": "whose payload does not inflate",
    "record_past_stream": "whose fields run past the stream",
}


def fonts_end_diagnostic(end: EmbeddedFontsEnd) -> PcbFontDiagnostic:
    """``font_embedded_fonts_end``, once per board: where Altium's load of
    the board's embedded fonts ends, and the records it leaves unread, each
    named by its full name, else its family (Rust
    ``fonts_end_diagnostic``)."""
    record = end.record.label if end.record is not None else ""
    record = record or "a record"
    later = ", ".join(name.label for name in end.unread)
    if later:
        not_loaded = (
            f"neither it nor the later records ({later}) is loaded, so their "
            "fonts count as not embedded"
        )
    else:
        not_loaded = "it is not loaded, so its font counts as not embedded"
    advice = _FONTS_END_ADVICE
    if end.reason == "header_count":
        message = (
            "Altium reads only as many of the board's embedded font records as "
            f"its EmbeddedFonts6 Header counts: the later records ({later}) are "
            "not loaded, so their fonts count as not embedded."
        )
    elif end.reason == "payload_cut_short":
        message = (
            "Altium stops responding when it opens this board, so it makes no "
            "outputs from it: the payload of the board's embedded font "
            f"{record} is cut short, and Altium inflates it without end. Here "
            f"{not_loaded}."
        )
        advice = (
            "Re-embed the fonts in Altium from installed copies; Altium cannot "
            "open a board whose payload is cut short."
        )
    else:
        message = (
            f"Altium stops loading the board's embedded fonts at {record}, "
            f"{_END_WHY[end.reason]} ('Class not registered' when the board "
            f"opens): {not_loaded}."
        )
    return PcbFontDiagnostic("font_embedded_fonts_end", "warning", message, advice)


def copy_unreadable_diagnostic(
    record: EmbeddedFontRecord, entries: Sequence[PcbFontUse]
) -> PcbFontDiagnostic:
    """``font_embedded_copy_unreadable``, once per record: a record of a
    family the Texts use whose copy cannot be read, even healed, and what
    each of the report's entries of its family is drawn from instead (Rust
    ``copy_unreadable_diagnostic``)."""
    corrected = (
        ", even with its collection offsets corrected"
        if record.collection_shift
        else ""
    )
    key = record.family.strip().lower()
    drawn = "; ".join(
        f"{entry.font} {_drawn_phrase(entry)}"
        for entry in entries
        if entry.family.strip().lower() == key
    )
    message = (
        f"The board's embedded copy of {record.altium_full_name()} cannot be "
        f"read{corrected}. Its texts are drawn as Altium draws them when "
        f"Windows refuses a copy: {drawn or 'no text uses it'}."
    )
    return PcbFontDiagnostic(
        "font_embedded_copy_unreadable",
        "warning",
        message,
        "Re-embed the font in Altium from an installed copy.",
    )


def _drawn_phrase(entry: PcbFontUse) -> str:
    """What an entry is drawn from, for another row's message."""
    if entry.altium == "replaced" and not entry.differs_from_altium:
        return f"is drawn in {_arial(entry)}, which Altium puts in its place"
    if entry.altium == "default_face" and not entry.differs_from_altium:
        return f"is drawn in {_arial(entry)}, Windows' default face"
    return {
        "record": f"is drawn from the board's embedded {entry.face}",
        "installed_file": f"is drawn from the installed {entry.face}",
        "embedded_copy": f"is drawn from the board's embedded copy of {entry.face}",
        "stand_in": f"is drawn with {entry.stand_in_face} in place of {entry.face}",
    }.get(entry.drawn_from, "is not drawn")


def font_file_missing_diagnostic(
    kind: PcbFontPathKind, path: str | os.PathLike[str]
) -> PcbFontDiagnostic:
    """``font_file_missing``, once per board: a font file or folder given to
    a view that does not exist, so no font is installed from it (Rust
    ``font_file_missing_diagnostic``). The path is named as given."""
    return PcbFontDiagnostic(
        "font_file_missing",
        "warning",
        f"The font {kind} {os.fspath(path)} given to the view does not exist, so "
        "no font is installed from it.",
    )


def text_without_ink_diagnostic() -> PcbFontDiagnostic:
    """``text_without_ink``: a Text whose glyphs have no outline in its
    font, which draws nothing, as Altium draws nothing for it (Rust
    ``text_without_ink_diagnostic``)."""
    return PcbFontDiagnostic(
        "text_without_ink",
        "info",
        "The text's glyphs have no outline in its font, so it draws nothing, "
        "as Altium draws nothing for it.",
    )


# Building an entry from a board ----------------------------------------------


@dataclass(frozen=True)
class _Drawn:
    """A choice of a Text's face, as the resolver draws it, and the face's
    full name and installed face, where an installed face is drawn."""

    choice: EmbeddedFontChoice
    name: str
    installed: InstalledTrueTypeFace | None


def font_use(
    family: str,
    bold: bool,
    italic: bool,
    uses: PcbFontUses,
    board: EmbeddedFontResolver,
    policy: FontPolicy = "altium",
    placement: GdiFontPlacement | None = None,
) -> PcbFontUse:
    """The report's entry of one font and style of a board (Rust
    ``font_use``): Altium's answer and face, and the face drawn here under
    ``policy``, chosen by ``board`` against its installed fonts, with the
    file its glyphs are read from (``choose_truetype_font``). ``placement``
    is the GDI layout of a Text of the font, read for its simulated bold and
    italic; without one, the face drawn is laid out here."""
    from altium_monkey.altium_text_to_polygon import choose_truetype_font

    installed = _installed_fonts(board)
    altium = board.choose(family, bold, italic, "altium")
    altium_drawn = _drawn(board, installed, family, bold, italic, "altium")
    drawn = _drawn(board, installed, family, bold, italic, policy)
    choice = choose_truetype_font(
        family, bold, italic, board, font_policy=policy, installed_fonts=installed
    )
    face_file = choice.face_file
    drawn_from = "none" if face_file is None else face_file.drawn_from
    layout = placement or _placement(family, bold, italic, board, policy, drawn_from)
    stand_in = None if face_file is None else face_file.stand_in
    return PcbFontUse(
        family=family,
        bold=bold,
        italic=italic,
        texts=uses.texts,
        layers=uses.layers,
        first_source=uses.first_source,
        altium=_ALTIUM_ANSWERS[altium.kind],
        replaced_reason=altium.replacement,
        altium_face=altium_drawn.name,
        face=drawn.name,
        record=drawn.choice.index if drawn.choice.kind == "record" else None,
        policy=policy,
        differs_from_altium=policy != "altium" and drawn.choice != altium_drawn.choice,
        standard=installed.is_standard(drawn.name),
        embedded=_embeds(board, drawn.name),
        embedded_copy_differs=_copy_differs(board, installed, drawn, drawn_from),
        drawn_from=drawn_from,
        file=_file(face_file, drawn.installed),
        given_file=_given_file(face_file, drawn.installed, installed),
        stand_in=stand_in,
        stand_in_face=None if face_file is None else _stand_in_face(face_file),
        metric_compatible=face_file is not None and face_file.metric_compatible,
        healed_shift=0 if face_file is None else face_file.healed_shift,
        simulated_bold=layout is not None and layout.simulated_bold,
        simulated_italic=layout is not None and layout.simulated_italic,
        embedded_faces=_family_faces(board, family),
        installed_styles=_installed_styles(installed, family),
        unconfirmed=_unconfirmed(board, family, bold, altium, altium_drawn),
        installed_cff=bool(installed.installed_cff_faces(family)),
    )


def font_report(
    entries: Sequence[PcbFontUse], installed_fonts: InstalledFonts
) -> PcbFontReport:
    """A board's report of these entries, in the order given (the record
    order of each font's first Text), judged by ``installed_fonts`` (Rust
    ``font_report``)."""
    return PcbFontReport(
        tuple(entries),
        PcbInstalledFontList(
            installed_fonts.kind,
            tuple(installed_fonts.font_files),
            tuple(installed_fonts.font_folders),
        ),
    )


_ALTIUM_ANSWERS: dict[str, PcbAltiumFont] = {
    "record": "embedded",
    "installed": "installed",
    "replaced": "replaced",
    "default_face": "default_face",
}


def _installed_fonts(board: EmbeddedFontResolver) -> InstalledFonts:
    from altium_monkey.altium_installed_fonts import InstalledFonts

    return board.installed_fonts or InstalledFonts.this_machine()


def _drawn(
    board: EmbeddedFontResolver,
    installed: InstalledFonts,
    family: str,
    bold: bool,
    italic: bool,
    policy: FontPolicy,
) -> _Drawn:
    """What a Text of the font is drawn from under ``policy``, a replaced
    font as the Arial request Altium makes in its place, with the face's
    full name."""
    picked = board.choose(family, bold, italic, policy)
    if picked.kind == "replaced":
        family, policy = "Arial", "altium"
    choice = board.drawn(family, bold, italic, policy)
    if choice.kind == "record" and choice.index is not None:
        return _Drawn(choice, board.records[choice.index].altium_full_name(), None)
    face = None
    if choice.kind == "installed":
        face = board.installed_face(family, bold, italic, policy)
    if face is None:
        face = _arial_face(installed, bold, italic)
    return _Drawn(choice, "" if face is None else face.full_name, face)


def _arial_face(
    installed: InstalledFonts, bold: bool, italic: bool
) -> InstalledTrueTypeFace | None:
    """Windows' default face, Arial in the request's style: the face of the
    list's Arial GDI maps the request to, else the standard list's."""
    from altium_monkey._altium_font_mapping import EmbeddedFontResolver
    from altium_monkey.altium_installed_fonts import InstalledFonts

    for fonts in (installed, InstalledFonts.standard_windows()):
        face = EmbeddedFontResolver((), installed_fonts=fonts).installed_face(
            "Arial", bold, italic, "altium"
        )
        if face is not None:
            return face
    return None


def _placement(
    family: str,
    bold: bool,
    italic: bool,
    board: EmbeddedFontResolver,
    policy: FontPolicy,
    drawn_from: str,
) -> GdiFontPlacement | None:
    """The GDI layout of a Text of the font, for its simulated bold and
    italic; none where no file reads."""
    from altium_monkey.altium_text_to_polygon import TrueTypeTextRenderer

    if drawn_from == "none":
        return None
    renderer = TrueTypeTextRenderer(
        font_policy=policy, installed_fonts=board.installed_fonts
    )
    return renderer.gdi_font_placement(
        family,
        _LAYOUT_HEIGHT_UNITS,
        is_bold=bold,
        is_italic=italic,
        font_resolver=board,
    )


def _same_name(first: str, second: str) -> bool:
    return first.strip().lower() == second.strip().lower()


def _embeds(board: EmbeddedFontResolver, full_name: str) -> bool:
    """Whether the board embeds a record of this full name."""
    return any(_same_name(r.altium_full_name(), full_name) for r in board.records)


def _copy_differs(
    board: EmbeddedFontResolver,
    installed: InstalledFonts,
    drawn: _Drawn,
    drawn_from: str,
) -> bool:
    """For a face drawn from an installed file that is not on the standard
    list: whether the board's readable copy of the same full name has other
    advances."""
    from altium_monkey._face_files import face_advances_differ

    face = drawn.installed
    if drawn_from != "installed_file" or face is None:
        return False
    if installed.is_standard(face.full_name):
        return False
    file = face.installed_file()
    if file is None:
        return False
    return any(
        record.path is not None
        and _same_name(record.altium_full_name(), face.full_name)
        and face_advances_differ(file.path, record.path, first_index=file.face_index)
        for record in board.records
    )


def _file(face_file: FaceFile | None, face: InstalledTrueTypeFace | None) -> str | None:
    """The file read, for an installed file (the installed face's own) and
    a stand-in (the bundled file)."""
    if face_file is None:
        return None
    if face_file.drawn_from == "installed_file" and face is not None:
        installed = face.installed_file()
        return None if installed is None else installed.path
    if face_file.drawn_from == "stand_in" and face_file.stand_in is not None:
        style = _stand_in_style(face_file)
        name = face_file.stand_in
        return str(
            _STAND_INS / name.lower() / f"{name}-{_STAND_IN_FILE_STYLES[style]}.ttf"
        )
    return None


def _given_file(
    face_file: FaceFile | None,
    face: InstalledTrueTypeFace | None,
    installed: InstalledFonts,
) -> bool:
    """Whether the face drawn is read from a font file the caller gave: an
    installed face's own file that the list was given
    (``InstalledFonts.gives_file``)."""
    if face_file is None or face_file.drawn_from != "installed_file" or face is None:
        return False
    file = face.installed_file()
    return file is not None and installed.gives_file(file.path)


def _stand_in_style(face_file: FaceFile) -> tuple[bool, bool]:
    """The style a stand-in is taken in: the Windows face's own."""
    weight = face_file.weight or 400
    return weight >= _BOLD_STAND_IN_WEIGHT, bool(face_file.italic)


def _stand_in_face(face_file: FaceFile) -> str | None:
    """The stand-in drawn, by its face's name (``Arimo Bold``)."""
    if face_file.drawn_from != "stand_in" or face_file.stand_in is None:
        return None
    bold, italic = _stand_in_style(face_file)
    words = ("Bold" if bold else "", "Italic" if italic else "")
    return " ".join((face_file.stand_in, *(word for word in words if word)))


def _family_faces(board: EmbeddedFontResolver, family: str) -> tuple[str, ...]:
    """The full names of the board's records of a family, each once."""
    key = family.strip().lower()
    names: list[str] = []
    for record in board.records:
        name = record.altium_full_name()
        if record.family.strip().lower() == key and name not in names:
            names.append(name)
    return tuple(names)


def _installed_styles(installed: InstalledFonts, family: str) -> tuple[str, ...]:
    """The styles of a family's installed faces, as Altium's check tells
    them apart (weight 700 or more is bold)."""
    styles = {(face.weight >= 700, face.italic) for face in installed.faces(family)}
    return tuple(word for style, word in _STYLE_WORDS.items() if style in styles)


def _unconfirmed(
    board: EmbeddedFontResolver,
    family: str,
    bold: bool,
    answer: EmbeddedFontChoice,
    altium: _Drawn,
) -> str | None:
    """The rules not yet checked against an Altium capture that choose or
    draw Altium's face (the spec's "Not yet confirmed"), in plain words:
    ``answer`` is Altium's, ``altium`` the face it draws."""
    rules: list[str] = []
    if (
        answer.kind == "replaced"
        and answer.replacement == AltiumFontAnswer.STYLE_NOT_INSTALLED
        and any(face.variation for face in _installed_fonts(board).faces(family))
    ):
        rules.append(
            "how Altium's font check counts the named instances of "
            f"{family}, a variable font"
        )
    kind = altium.choice.kind
    registered = board.registered_records(family)
    if kind in ("record", "installed") and len(registered) >= 2:
        rules.append(
            f"the face Windows chooses among the board's {len(registered)} "
            f"registered faces of {family}"
        )
    face = altium.installed
    if kind == "installed" and face is not None and face.variation:
        rules.append(
            f"how Altium counts {face.full_name}, a named instance of a variable font"
        )
    index = altium.choice.index
    if (
        kind == "record"
        and index is not None
        and family.strip().lower() in _FONT_ALIASES
        and board.records[index].style()[0] != bold
    ):
        rules.append(
            f"the face Windows draws for {family}, a Windows font alias, from a "
            "registered face of another weight"
        )
    return "; ".join(rules) or None


# JSON -------------------------------------------------------------------------


def _source_json(source: PcbFontSource) -> JsonObject:
    return {
        "source": None if source.source is None else list(source.source),
        "designator": source.designator,
        "location": None if source.location is None else list(source.location),
    }


def _source_from(data: Mapping[str, object]) -> PcbFontSource:
    raw = data.get("source")
    location = data.get("location")
    record = None
    if isinstance(raw, list) and len(raw) == 2:
        collection, index = cast(list[object], raw)
        record = (str(collection), int(cast(int, index)))
    point = None
    if isinstance(location, list) and len(location) == 2:
        x, y = cast(list[float], location)
        point = (float(x), float(y))
    return PcbFontSource(record, str(data.get("designator") or ""), point)


def _strings(value: object) -> tuple[str, ...]:
    return tuple(str(item) for item in cast(list[object], value or []))


def _optional_int(value: object) -> int | None:
    return None if value is None else int(cast(int, value))


def optional_text(value: object) -> str | None:
    """A JSON value as text, None kept."""

    return None if value is None else str(value)
