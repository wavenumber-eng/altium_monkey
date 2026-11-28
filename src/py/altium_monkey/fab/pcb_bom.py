"""Altium's PCB BOM of a board's Fab view (``Fab.to_bom``).

The file is the CSV Altium's BOM writes from the PcbDoc with its flat view
of one row per part: a header line and an empty line, then one row per
fitted part of the view's BOM lines, each field quoted (a quote inside one
doubled, where the Pick and Place file leaves it): Name (the part's comment),
Description, LibRef (its line's design number less its library name),
Quantity (1) and Designator. Altium's writer leaves out the kinds its BOM
leaves out (graphical, net tie and standard no-BOM parts) and sorts the
rows by its SortOrder ``Comment=Up``: by Comment, two Comments that start
with a number comparing by that number alone, then Description, then
Designator, text compared logically (digit runs by value, case ignored).
The writer only formats: the view states each part and its line.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from fractions import Fraction
from functools import cmp_to_key
from typing import TYPE_CHECKING

from altium_monkey.fab.pick_place import NO_BOM_KINDS, ansi_lines

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView

_HEADER = ("Name", "Description", "LibRef", "Quantity", "Designator")
# The output's name, which Altium's BOM file name starts with: the name
# Altium's OutJob editor gives a new BOM output, as far as known (no
# capture of the editor shows it).
_OUTPUT_NAME = "Bill of Materials"
_RUN = re.compile(r"\d+|\D+")
_LEADING = re.compile(r"^\s*(\d+(?:\.\d+)?)")

# A row: comment, description, library reference, designator.
type BomRow = tuple[str, str, str, str]


def pcb_bom_file_name(stem: str, variant: str | None) -> str:
    """The BOM's file name as Altium names a BOM output of the PcbDoc:
    ``<output name>-<stem>.csv``, the variant in brackets after the stem,
    the output named ``Bill of Materials``."""

    suffix = f"({variant})" if variant else ""
    return f"{_OUTPUT_NAME}-{stem}{suffix}.csv"


def pcb_bom_rows(view: FabView) -> list[BomRow]:
    """The BOM's rows in Altium's order: each fitted part of every BOM line,
    but the no-BOM kinds."""

    by_id = {component.id: component for component in view.placements()}
    rows: list[BomRow] = []
    for line in view.bom():
        if not line.fitted:
            continue
        library_reference = _library_reference(line.design_number)
        for item in line.components:
            component = by_id[item]
            if component.kind in NO_BOM_KINDS:
                continue
            listed = component.output_designator
            rows.append(
                (
                    component.comment if isinstance(component.comment, str) else "",
                    component.description
                    if isinstance(component.description, str)
                    else "",
                    library_reference,
                    listed if isinstance(listed, str) else component.designator,
                )
            )
    return sorted(rows, key=cmp_to_key(_row_order))


def pcb_bom_csv(rows: Sequence[BomRow]) -> bytes:
    """The file's bytes: the header line, an empty line, then each row, each
    field quoted and a quote inside one doubled, as Altium writes them
    (``ansi_lines``)."""

    lines = [",".join(_HEADER), ""]
    lines.extend(
        ",".join(
            '"{}"'.format(value.replace('"', '""'))
            for value in (comment, description, library, "1", name)
        )
        for comment, description, library, name in rows
    )
    return ansi_lines(lines)


def _library_reference(design_number: str) -> str:
    """A design number's library reference: what follows its library
    name and ``:`` (Altium's ``$LibraryName:$DesignItemId``), else the whole
    design number."""

    _, colon, reference = design_number.partition(":")
    return reference if colon else design_number


def _row_order(a: BomRow, b: BomRow) -> int:
    """SortOrder ``Comment=Up``: Comment, then Description, then
    Designator."""

    return _comment(a[0], b[0]) or _logical(a[1], b[1]) or _logical(a[3], b[3])


def _comment(a: str, b: str) -> int:
    """Two Comments that start with numbers compare by those numbers alone
    (2.2uF, 2.2uH and 2.2k tie); others logically."""

    match_a, match_b = _LEADING.match(a), _LEADING.match(b)
    if match_a and match_b:
        value_a, value_b = Fraction(match_a.group(1)), Fraction(match_b.group(1))
        return (value_a > value_b) - (value_a < value_b)
    return _logical(a, b)


def _logical(a: str, b: str) -> int:
    """Altium's BOM text order: digit runs by value, the rest without
    case."""

    runs_a, runs_b = _RUN.findall(a.casefold()), _RUN.findall(b.casefold())
    for x, y in zip(runs_a, runs_b):
        order = _run_order(x, y)
        if order:
            return order
    return (len(runs_a) > len(runs_b)) - (len(runs_a) < len(runs_b))


def _run_order(x: str, y: str) -> int:
    if x.isdigit() and y.isdigit():
        return (int(x) > int(y)) - (int(x) < int(y))
    if x.isdigit() != y.isdigit():
        return -1 if x.isdigit() else 1
    return (x > y) - (x < y)
