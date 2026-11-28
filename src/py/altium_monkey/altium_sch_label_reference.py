"""
What a schematic Label whose whole text is `=Name` refers to.

Altium's special strings (level 4) win over the current variant's parameters
(level 3), which win over document, sheet-symbol and project parameters
(levels 2 to 0) (Altium's parameter evaluation). Of the special strings only
`VariantName` is a design fact (Altium's parameter lookup: the current variant's
description, or `[No Variations]`). Owner parameters (level 5) are the
caller's to check. The Rust twin is
`altium_monkey_schematic::label_parameter_reference`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .altium_api_markers import public_api

# The special strings the native document-literal path reserves, the same
# list as Rust `source_document_literal_native::RESERVED`.
_SPECIAL_STRINGS = frozenset(
    name.upper()
    for name in (
        "CurrentDate",
        "CurrentTime",
        "DocumentFullPathAndName",
        "DocumentName",
        "ModifiedDate",
        "ProjectName",
        "Rule",
        "SheetSymbolDesignator",
        "CalculateFormula",
        "Application_BuildNumber",
        "PCBConfigurationName",
        "VariantName",
        "Item",
        "ItemRevision",
        "ItemAndRevision",
        "ItemRevisionBase",
        "ItemRevisionLevel1",
        "ItemRevisionLevel2",
        "ItemRevisionLevel1AndBase",
        "ItemRevisionLevel2AndLevel1",
        # Object-level names, not project facts.
        "CurrentFootprint",
        "Comment",
        "Designator",
        "Description",
    )
)
# Names the formula evaluator reads as constants, not parameters.
_EVALUATOR_NAMES = frozenset(
    name.upper() for name in ("pi", "e", "value", "NaN", "Infinity")
)


@public_api
@dataclass(frozen=True)
class SchLabelParameterReference:
    """
    One `=Name` Label reference.

    `kind` is `"selected_variant_name"` for `=VariantName`, with `name`
    `None`, or `"parameter"` for a plain parameter name that no special string
    takes, with that name as written.
    """

    kind: Literal["selected_variant_name", "parameter"]
    name: str | None = None


def _terminal_identifier(name: str) -> bool:
    if not name.isascii() or not name:
        return False
    first = name[0]
    return (first.isalpha() or first == "_") and all(
        character.isalnum() or character == "_" for character in name
    )


@public_api
def label_parameter_reference(text: str) -> SchLabelParameterReference | None:
    """
    Classify a Label's text.

    Returns `None` when the text is not one `=Name` reference to the current
    variant or to a parameter that a variant can set: plain text, an
    expression, or another special string such as `=CurrentDate`.
    """
    if not text.startswith("="):
        return None
    name = text[1:]
    key = name.upper() if name.isascii() else None
    if key == "VARIANTNAME":
        return SchLabelParameterReference("selected_variant_name")
    if key is None or key.startswith("VERSIONCONTROL_"):
        return None
    if (
        not _terminal_identifier(name)
        or key in _SPECIAL_STRINGS
        or key in _EVALUATOR_NAMES
    ):
        return None
    return SchLabelParameterReference("parameter", name)


__all__ = ["SchLabelParameterReference", "label_parameter_reference"]
