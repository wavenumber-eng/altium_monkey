"""Altium's Pick and Place file of a board's Fab view (``Fab.to_pnp``).

The file is the CSV Altium's Pick and Place output writes: a header (the
file's name, the output's date and time, the variant and the units), then
one quoted row per part it places, in the view's component order:
Designator, Comment, Layer, Footprint, Center-X, Center-Y, Rotation and
Description. A centre is the part's Pick and Place centre less the board's
user origin, in millimetres to four places or in mils to three. Altium's
writer leaves out the parts the variant does not fit, a panel's copies when
the panel settings leave them out, and the kinds its BOM leaves out
(graphical, net tie and standard no-BOM parts), as it does without Include
Standard No BOM. The writer only formats: the view states each part's
designator, comment, description, placement and centre.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from fractions import Fraction
from typing import TYPE_CHECKING

from msgspec import UNSET

from altium_monkey.altium_text_codec import encode_altium_ansi_best_fit
from altium_monkey.fab_view_contracts.generated import FabPanelOptions

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import FabComponent, FabPnpUnits

# The kinds Altium's BOM leaves out, which its Pick and Place leaves out
# without Include Standard No BOM.
NO_BOM_KINDS = frozenset({"graphical", "net_tie", "standard_no_bom"})
# A unit's nanometres and the places Altium writes it to.
_UNITS: dict[str, tuple[int, int]] = {"mm": (1_000_000, 4), "mil": (25_400, 3)}
_COLUMNS = (
    "Designator",
    "Comment",
    "Layer",
    "Footprint",
    "Center-X({units})",
    "Center-Y({units})",
    "Rotation",
    "Description",
)
_RULE = "=" * 120


def pick_place_file_name(stem: str, variant: str | None) -> str:
    """Altium's name of a board's Pick and Place file: ``Pick Place for
    <stem>.csv``, the variant in brackets after the stem."""

    suffix = f"({variant})" if variant else ""
    return f"Pick Place for {stem}{suffix}.csv"


def pick_place_components(view: FabView) -> tuple[FabComponent, ...]:
    """The parts the file lists, in the view's order: the fitted ones of
    every kind but Altium's no-BOM kinds, a panel's copies' ones only when
    the panel settings list them."""

    panel = view.context().panel
    copies = (panel if panel is not UNSET else FabPanelOptions()).copies_in_pnp
    return tuple(
        component
        for component in view.placements()
        if component.fitted
        and component.kind not in NO_BOM_KINDS
        and (copies or component.copy is UNSET)
    )


def pick_place_csv(
    view: FabView,
    components: Sequence[FabComponent],
    *,
    name: str,
    units: FabPnpUnits,
) -> bytes:
    """The file's bytes: its header, then one row per part (CRLF lines),
    as Altium writes them (``ansi_lines``)."""

    lines = [*_header(view, name, units), _row(_columns(units))]
    origin = view.board().origin
    lines.extend(
        _row(_values(component, origin.x, origin.y, units)) for component in components
    )
    return ansi_lines(lines)


def ansi_lines(lines: Sequence[str]) -> bytes:
    """Lines as Altium writes a Pick and Place or BOM file: each ended by
    CRLF, in Windows-1252, a character outside it by Windows' best fit
    (U+03A9 as ``O``), else ``?``."""

    return encode_altium_ansi_best_fit("".join(f"{line}\r\n" for line in lines))


def _header(view: FabView, name: str, units: str) -> list[str]:
    context = view.context()
    project = context.project
    variant = project.variant if project is not UNSET else UNSET
    moment = _moment(context.output_strings.moment)
    return [
        "Altium Designer Pick and Place Locations",
        name,
        "",
        _RULE,
        "File Design Information:",
        "",
        f"Date:       {moment:%d/%m/%y}",
        f"Time:       {moment:%H:%M}",
        "Revision:   Not in VersionControl",
        f"Variant:    {variant if isinstance(variant, str) else 'No variations'}",
        f"Units used: {units}",
        "",
    ]


def _moment(text: str | object) -> datetime:
    """The output's moment as the view's context states it, else now."""

    if isinstance(text, str):
        return datetime.fromisoformat(text)
    return datetime.now()


def _columns(units: str) -> list[str]:
    return [column.format(units=units) for column in _COLUMNS]


def _values(
    component: FabComponent, origin_x: int, origin_y: int, units: str
) -> list[str]:
    listed = component.output_designator
    return [
        listed if isinstance(listed, str) else component.designator,
        component.comment if isinstance(component.comment, str) else "",
        "BottomLayer" if component.side == "bottom" else "TopLayer",
        # Altium's writer writes a footprint's spaces as underscores.
        component.footprint.replace(" ", "_"),
        _length(int(component.center.x) - origin_x, units),
        _length(int(component.center.y) - origin_y, units),
        _angle(component.rotation),
        component.description if isinstance(component.description, str) else "",
    ]


def _row(values: Sequence[str]) -> str:
    """One CSV row: each field quoted, a quote inside a field left as it is,
    as Altium writes it."""

    return ",".join(f'"{value}"' for value in values)


def _length(nm: int, units: str) -> str:
    """A length in the file's units to Altium's places, rounded half away
    from zero."""

    per_unit, places = _UNITS[units]
    return _fixed(Fraction(nm, per_unit), places)


def _angle(millidegrees: int) -> str:
    """A rotation in degrees, without a fraction where it is whole."""

    text = _fixed(Fraction(millidegrees, 1000), 3)
    return text.rstrip("0").rstrip(".") if "." in text else text


def _fixed(value: Fraction, places: int) -> str:
    scaled = abs(value) * 10**places
    whole = int(scaled + Fraction(1, 2))
    sign = "-" if value < 0 and whole else ""
    digits = str(whole).rjust(places + 1, "0")
    if not places:
        return f"{sign}{digits}"
    return f"{sign}{digits[:-places]}.{digits[-places:]}"
