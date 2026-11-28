"""Shared schematic parameter substitution with lazy request collaborators."""

from __future__ import annotations

from collections.abc import Callable, Collection
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from datetime import datetime


class SubstitutionOptions(Protocol):
    @property
    def substitute_parameters(self) -> bool: ...

    @property
    def fallback_project_parameters_for_star(self) -> bool: ...


class SubstitutionContext(Protocol):
    @property
    def options(self) -> SubstitutionOptions: ...

    @property
    def parameters(self) -> dict[str, str]: ...

    @property
    def project_parameters(self) -> dict[str, str]: ...

    @property
    def document_path(self) -> str | None: ...

    @property
    def _paint_ir_staging(self) -> bool: ...

    def _paint_ir_schematic_parameters(self) -> dict[str, str]: ...

    def substitute_parameters(self, text: str) -> str: ...

    @staticmethod
    def _is_simple_parameter_reference(text: str) -> bool: ...

    def _direct_parameter_name(self, text: str) -> str | None: ...

    def _substitute_parameter_alias(self, value: str) -> str: ...

    def _substitute_direct_parameter(
        self,
        text: str,
        schematic: dict[str, str],
        defaults: dict[str, str],
        lookup: Callable[[dict[str, str], str], str | None],
        allow_star: Callable[[str], bool],
    ) -> str | None: ...

    def _substitute_direct_star_parameter(
        self,
        name: str,
        lookup: Callable[[dict[str, str], str], str | None],
        allow_star: Callable[[str], bool],
    ) -> str: ...

    def _paint_ir_star_parameter(self, name: str) -> str: ...

    @staticmethod
    def _document_modified_date_parameter(document_path: str) -> str: ...


def _paint_ir_schematic_parameters(self: SubstitutionContext) -> dict[str, str]:
    """Return sheet parameters with Altium's empty-value project fallback.

    Altium's schematic parameter provider shows a same-named project
    parameter when a document parameter is empty or ``*``. Paint IR mirrors
    that; the legacy SVG path keeps its existing empty-value behavior.
    """
    if not self._paint_ir_staging or not self.project_parameters:
        return self.parameters
    project = {key.lower(): value for key, value in self.project_parameters.items()}
    return {
        key: project.get(key.lower(), value) if value == "" else value
        for key, value in self.parameters.items()
    }


def substitute_parameters(
    self: SubstitutionContext,
    text: str,
    *,
    native_fallbacks: Callable[[], Collection[str]],
) -> str:
    """
    Substitute parameter references in text.

    Altium uses =PARAM_NAME syntax for parameter placeholders.
    Supports:
    - Simple: "=ENGINEER" -> "John Smith"
    - Compound: "=SheetNumber of =SheetTotal" -> "1 of 3"
    - Special params: "=VariantName" -> "[No Variations]" when not set

    Priority order:
    1. Schematic-level parameters (self.parameters)
    2. Project-level parameters (self.project_parameters)
    3. System defaults (e.g., VariantName)
    4. Keep original text if not found

    Args:
        text: Text that may contain parameter references

    Returns:
        Text with parameter references replaced
    """
    if not self.options.substitute_parameters or not text or "=" not in text:
        return text
    if _ACTIVE_ALIASES.get() or not self._is_simple_parameter_reference(text):
        return _substitute_parameters(self, text, native_fallbacks=native_fallbacks)
    # Altium's expression calculation throws on an expression already being
    # calculated,
    # and the evaluator keeps the formula's raw text: Altium draws a label
    # "=LoopA" whose chain loops as "=LoopA" (Altium capture).
    token = _ACTIVE_ALIASES.set(frozenset({text.upper()}))
    try:
        return _substitute_parameters(self, text, native_fallbacks=native_fallbacks)
    except _AliasLoop:
        return text
    finally:
        _ACTIVE_ALIASES.reset(token)


def _substitute_parameters(
    self: SubstitutionContext,
    text: str,
    *,
    native_fallbacks: Callable[[], Collection[str]],
) -> str:
    import re

    system_defaults = {"variantname": "[No Variations]"}
    schematic_parameters = self._paint_ir_schematic_parameters()

    def lookup_case_insensitive(values: dict[str, str], param_lower: str) -> str | None:
        for key, value in values.items():
            if key.lower() == param_lower:
                return value
        return None

    def allow_star_project_fallback(param_lower: str) -> bool:
        return (
            self.options.fallback_project_parameters_for_star
            or param_lower in native_fallbacks()
        )

    def build_expression_parameters() -> dict[str, str]:
        resolved: dict[str, str] = (
            {key.lower(): value for key, value in self.project_parameters.items()}
            if self._paint_ir_staging
            else {}
        )
        for key, value in schematic_parameters.items():
            key_lower = key.lower()
            if value == "*" and allow_star_project_fallback(key_lower):
                project_value = lookup_case_insensitive(
                    self.project_parameters, key_lower
                )
                if project_value:
                    resolved[key_lower] = project_value
                    continue
            resolved[key_lower] = value
        for key, value in system_defaults.items():
            resolved.setdefault(key, value)
        return resolved

    if text.startswith("=") and ("+" in text or "'" in text):
        from .altium_netlist_common import _evaluate_altium_expression

        return _evaluate_altium_expression(text[1:], build_expression_parameters())
    direct_value = self._substitute_direct_parameter(
        text,
        schematic_parameters,
        system_defaults,
        lookup_case_insensitive,
        allow_star_project_fallback,
    )
    if direct_value is not None:
        return direct_value

    def replace_param(match: re.Match[str]) -> str:
        param_name = match.group(1)
        param_lower = param_name.lower()
        schematic_value = lookup_case_insensitive(schematic_parameters, param_lower)
        if schematic_value == "*":

            def star_value() -> str:
                if allow_star_project_fallback(param_lower) and self.project_parameters:
                    project_value = lookup_case_insensitive(
                        self.project_parameters, param_lower
                    )
                    if project_value:
                        return project_value
                if self._paint_ir_staging and param_lower == "modifieddate":
                    return match.group(0)
                return "*"

            return star_value()
        if schematic_value is not None:
            if schematic_value == match.group(0):
                schematic_value = None
            else:
                resolved_value = self._substitute_parameter_alias(schematic_value)
                if resolved_value != schematic_value:
                    return resolved_value
        if schematic_value is not None:
            return schematic_value
        project_value = lookup_case_insensitive(self.project_parameters, param_lower)
        if project_value:
            return project_value
        if param_lower in system_defaults:
            return system_defaults[param_lower]
        return match.group(0)

    result = re.sub("=([A-Za-z_][A-Za-z0-9_]*)", replace_param, text)
    return result


def _is_simple_parameter_reference(text: str) -> bool:
    return (
        text.startswith("=")
        and "=" not in text[1:]
        and ("+" not in text)
        and ("'" not in text)
    )


def _direct_parameter_name(self: SubstitutionContext, text: str) -> str | None:
    if not self._is_simple_parameter_reference(text):
        return None
    name = text[1:].strip()
    if name and (not self._paint_ir_staging or text == f"={name}"):
        return name.lower()
    return None


class _AliasLoop(Exception):
    """An alias chain reached a formula it is already following."""


# Aliases being followed in this call chain, by uppercase formula text.
_ACTIVE_ALIASES: ContextVar[frozenset[str]] = ContextVar(
    "_ACTIVE_ALIASES", default=frozenset()
)


def _substitute_parameter_alias(self: SubstitutionContext, value: str) -> str:
    if isinstance(value, str) and self._is_simple_parameter_reference(value):
        active = _ACTIVE_ALIASES.get()
        key = value.upper()
        if key in active:
            raise _AliasLoop
        token = _ACTIVE_ALIASES.set(active | {key})
        try:
            resolved = self.substitute_parameters(value)
        finally:
            _ACTIVE_ALIASES.reset(token)
        if resolved != value:
            return resolved
    return value


@dataclass(frozen=True, slots=True)
class _Alias:
    """A direct name's row holds ``value``, substituted in turn."""

    value: str


def _substitute_direct_parameter(
    self: SubstitutionContext,
    text: str,
    schematic: dict[str, str],
    defaults: dict[str, str],
    lookup: Callable[[dict[str, str], str], str | None],
    allow_star: Callable[[str], bool],
) -> str | None:
    """A whole "=Name" text. Altium recurses once per "=Other" link; this
    loop follows the links in turn, so a chain of any length takes no stack
    (twin of Rust ``template_value``)."""
    name = self._direct_parameter_name(text)
    if name is None:
        return None
    active = set(_ACTIVE_ALIASES.get())
    followed: list[str] = []
    while True:
        row = _direct_row(self, text, name, schematic, defaults, lookup, allow_star)
        value = row.value if isinstance(row, _Alias) else None
        if value is None or not self._is_simple_parameter_reference(value):
            result = _unfollowed_row(self, row, text, followed, active)
            break
        if value.upper() in active:
            raise _AliasLoop
        active.add(value.upper())
        followed.append(value)
        next_name = self._direct_parameter_name(value)
        if next_name is None:
            result = _substitute_with_aliases(self, value, active)
            break
        text, name = value, next_name
    return _unwind_aliases(self, result, followed)


def _unfollowed_row(
    self: SubstitutionContext,
    row: str | None | _Alias,
    text: str,
    followed: list[str],
    active: set[str],
) -> str | None:
    """The display of a row that holds no "=Name" alias to follow."""
    if isinstance(row, _Alias):
        return row.value
    if row is None and followed:
        # A followed name no row answers is substituted token by token.
        return _substitute_with_aliases(self, text, active)
    return row


def _unwind_aliases(
    self: SubstitutionContext, result: str | None, followed: list[str]
) -> str | None:
    """Apply each followed alias's rule, innermost first."""
    for value in reversed(followed):
        if self._paint_ir_staging and result == value:
            # Altium's formula evaluation reads a name no level holds
            # as empty, so a chain that ends in one leaves the label its own
            # text. An Altium capture: =Revision, whose row is =PCARevision with
            # no PCARevision, reads =Revision.
            result = ""
    return result


def _direct_row(
    self: SubstitutionContext,
    text: str,
    name: str,
    schematic: dict[str, str],
    defaults: dict[str, str],
    lookup: Callable[[dict[str, str], str], str | None],
    allow_star: Callable[[str], bool],
) -> str | None | _Alias:
    """The display of the whole "=Name" ``text``, or the row value to follow."""
    value = lookup(schematic, name)
    special = _paint_ir_special_value(self, name, value)
    if special is not None:
        return special
    if value == text:
        value = None
    if (
        self._paint_ir_staging
        and name in {"sheetnumber", "sheettotal"}
        and (value == "")
    ):
        return text
    if value == "*":
        return self._substitute_direct_star_parameter(name, lookup, allow_star)
    if value is not None:
        return _Alias(value)
    project_value = lookup(self.project_parameters, name)
    if project_value is not None:
        return project_value
    return defaults.get(name)


def _substitute_with_aliases(
    self: SubstitutionContext, text: str, active: set[str]
) -> str:
    """Substitute ``text`` while the aliases in ``active`` are followed."""
    token = _ACTIVE_ALIASES.set(frozenset(active))
    try:
        return self.substitute_parameters(text)
    finally:
        _ACTIVE_ALIASES.reset(token)


def _substitute_direct_star_parameter(
    self: SubstitutionContext,
    name: str,
    lookup: Callable[[dict[str, str], str], str | None],
    allow_star: Callable[[str], bool],
) -> str:
    if allow_star(name) and self.project_parameters:
        value = lookup(self.project_parameters, name)
        if value is not None:
            return value
    return self._paint_ir_star_parameter(name)


# Altium's version-control special string display names.
_VCS_SPECIAL_STRINGS = frozenset(
    {
        "versioncontrol_revnumber",
        "versioncontrol_revnumbershort",
        "versioncontrol_projfolderrevnumber",
        "versioncontrol_projfolderrevnumbershort",
    }
)


# The Item special strings (managed item and revision), by lowercase name.
_ITEM_SPECIAL_STRINGS = {
    name.lower(): name
    for name in (
        "Item",
        "ItemRevision",
        "ItemAndRevision",
        "ItemRevisionBase",
        "ItemRevisionLevel1",
        "ItemRevisionLevel2",
        "ItemRevisionLevel1AndBase",
        "ItemRevisionLevel2AndLevel1",
    )
}


def _paint_ir_special_value(
    self: SubstitutionContext, name: str, row_value: str | None
) -> str | None:
    """Altium's special strings that win over a document row, for a whole
    "=Name" text in paint (inline tokens keep their existing rules).

    - Altium's version-control revision strings: with no version control
      manager and no resolver value these read "Not in version control".
    - Altium's document parameter override: a same-named
      document row of DocumentName or ModifiedDate shows the file's name or
      its last write date (UTC), whatever the row holds.
    Both follow an Altium capture.
    """
    if not self._paint_ir_staging:
        return None
    if not self.project_parameters:
        # A free document has no item: each Item special string reads
        # "<Name> not interpreted" and DocumentFullPathAndName the path the
        # document was opened from (capture of a free sheet).
        item = _ITEM_SPECIAL_STRINGS.get(name)
        if item is not None:
            return f"{item} not interpreted"
        if name == "documentfullpathandname" and self.document_path:
            from .altium_schdoc import _display_document_path

            return _display_document_path(self.document_path)
    if name in _VCS_SPECIAL_STRINGS:
        for key, value in self.project_parameters.items():
            if key.lower() == name and value:
                return value
        return "Not in version control"
    if row_value is not None and name in ("documentname", "modifieddate"):
        value = self._paint_ir_star_parameter(name)
        if value != "*":
            return value
    return None


def _paint_ir_star_parameter(
    self: SubstitutionContext,
    name: str,
    *,
    now: Callable[[], datetime],
    basename: Callable[[str], str],
) -> str:
    if not self._paint_ir_staging:
        return "*"
    if name == "modifieddate" and self.document_path:
        return self._document_modified_date_parameter(self.document_path)
    if name == "currentdate":
        current = now()
        return f"{current.month}/{current.day}/{current.year}"
    if name == "currenttime":
        # DateTime.Now.ToLongTimeString(): this host's long time format is
        # h:mm:ss tt (project captures draw 8:21:48 PM), the twin of the
        # M/D/YYYY short date above.
        current = now()
        hour = current.hour % 12 or 12
        half = "AM" if current.hour < 12 else "PM"
        return f"{hour}:{current.minute:02d}:{current.second:02d} {half}"
    if name == "documentname" and self.document_path:
        return basename(self.document_path)
    return "*"


def _document_modified_date_parameter(
    document_path: str, *, read_modified: Callable[[str], datetime]
) -> str:
    try:
        modified = read_modified(document_path)
    except OSError:
        return "*"
    return f"{modified.month}/{modified.day}/{modified.year}"
