"""The Fab view's BOM grouping and field map (contract 2.14).

``bom_lines`` groups the components it is given into BOM lines by the rules'
key templates and fills each line's fields from its first component. It holds
no panel or variant logic: the caller passes the components a BOM counts, in
the order it lists them. The Fab view calls it for ``bom()``; Rust's
``altium_monkey_fab::bom::bom_lines`` is the twin. Lines, rules and
parameters are the view's generated types.

A template is literal text and ``$Name`` keywords, a name being a letter or
``_`` followed by letters, digits or ``_``; a ``$`` not followed by one is
literal. A keyword names a component property (``$DesignItemId``,
``$LibraryName``, ``$Footprint``, ``$Package``, ``$FootprintDescription``,
``$Description``, ``$Comment``), matched exactly, else a component parameter
matched without case, the first by parameter order. A keyword that names
neither gives the empty string and is listed in the result's
``unknown_keywords``, each once.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from altium_monkey.fab_view_contracts.generated import (
    FabBomLine,
    FabBomRules,
    FabParameter,
)

__all__ = (
    "FabBomComponent",
    "FabBomResult",
    "altium_bom_rules",
    "bom_lines",
)

_KEYWORD = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")


@dataclass(frozen=True, slots=True)
class FabBomComponent:
    """One component as the BOM reads it: its id, whether it is fitted, its
    seven property values and its parameters, resolved for the variant."""

    id: str
    fitted: bool = True
    design_item_id: str = ""
    library_name: str = ""
    footprint: str = ""
    package: str = ""
    footprint_description: str = ""
    description: str = ""
    comment: str = ""
    parameters: Sequence[FabParameter] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class FabBomResult:
    """The BOM lines, and the keywords that named neither a property nor a
    parameter of the component they were read on, first seen first."""

    lines: list[FabBomLine]
    unknown_keywords: list[str]


def altium_bom_rules() -> FabBomRules:
    """Altium's IPC-2581 BOM: one line per design number and package, its
    design number ``$LibraryName:$DesignItemId``, its part number the
    package, its description the component's and its footprint's joined by
    `` / ``, else the footprint, and no characteristics."""

    return FabBomRules()


def bom_lines(
    components: Sequence[FabBomComponent], rules: FabBomRules
) -> FabBomResult:
    """The BOM lines of ``components`` under ``rules``: components whose key
    templates and fitted state agree share a line, in the order given; lines
    are ordered by their first component and numbered ``bom.<n>`` from 0."""

    unknown: list[str] = []
    groups: dict[tuple[object, ...], list[FabBomComponent]] = {}
    for component in components:
        key = tuple(_evaluate(template, component, unknown) for template in rules.key)
        groups.setdefault((*key, component.fitted), []).append(component)
    lines: list[FabBomLine] = []
    for members in groups.values():
        first = members[0]
        lines.append(
            FabBomLine(
                id=f"bom.{len(lines)}",
                components=tuple(member.id for member in members),
                quantity=len(members),
                design_number=_evaluate(rules.design_number, first, unknown),
                part_number=_evaluate(rules.part_number, first, unknown),
                description=_description(rules, first, unknown),
                characteristics=tuple(
                    FabParameter(name=name, value=_evaluate(f"${name}", first, unknown))
                    for name in rules.characteristics
                ),
                fitted=first.fitted,
            )
        )
    return FabBomResult(lines=lines, unknown_keywords=unknown)


def _description(
    rules: FabBomRules, component: FabBomComponent, unknown: list[str]
) -> str:
    values = [_evaluate(template, component, unknown) for template in rules.description]
    present = [value for value in values if value]
    if present:
        return rules.description_separator.join(present)
    return _evaluate(rules.description_fallback, component, unknown)


def _names_package(rules: FabBomRules) -> bool:
    """Whether a template of ``rules`` reads ``$Package``, the component's
    package name, so that its lines need the view's package table."""

    templates = (
        *rules.key,
        rules.design_number,
        rules.part_number,
        *rules.description,
        rules.description_fallback,
        *(f"${name}" for name in rules.characteristics),
    )
    return any(
        match.group(1) == "Package"
        for template in templates
        for match in _KEYWORD.finditer(template)
    )


def _evaluate(template: str, component: FabBomComponent, unknown: list[str]) -> str:
    def value(match: re.Match[str]) -> str:
        name = match.group(1)
        found = _keyword(name, component)
        if found is None:
            if name not in unknown:
                unknown.append(name)
            return ""
        return found

    return _KEYWORD.sub(value, template)


def _keyword(name: str, component: FabBomComponent) -> str | None:
    properties = {
        "DesignItemId": component.design_item_id,
        "LibraryName": component.library_name,
        "Footprint": component.footprint,
        "Package": component.package,
        "FootprintDescription": component.footprint_description,
        "Description": component.description,
        "Comment": component.comment,
    }
    if name in properties:
        return properties[name]
    folded = name.casefold()
    return next(
        (
            parameter.value
            for parameter in component.parameters
            if parameter.name.casefold() == folded
        ),
        None,
    )
