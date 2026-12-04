"""Shared schematic parameter substitution with lazy request collaborators."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

_PARAM_TOKEN_RE = re.compile(r"=([A-Za-z_][A-Za-z0-9_]*)")
_SIMPLE_ALIAS_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_LEADING_PARAM_RE = re.compile(r"^=([A-Za-z_][A-Za-z0-9_]*)")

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
        resolved: dict[str, str] = {
            key.lower(): value for key, value in self.project_parameters.items()
        }
        for key, value in schematic_parameters.items():
            key_lower = key.lower()
            if value == "*" and allow_star_project_fallback(key_lower):
                project_value = lookup_case_insensitive(
                    self.project_parameters, key_lower
                )
                if project_value:
                    resolved[key_lower] = project_value
                    continue
            if value == "" and key_lower in resolved:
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
        return _replace_param_match(
            self,
            match,
            schematic_parameters,
            system_defaults,
            lookup_case_insensitive,
            allow_star_project_fallback,
        )

    return _PARAM_TOKEN_RE.sub(replace_param, text)


def _replace_param_match(
    self: SubstitutionContext,
    match: re.Match[str],
    schematic_parameters: dict[str, str],
    system_defaults: dict[str, str],
    lookup: Callable[[dict[str, str], str], str | None],
    allow_star: Callable[[str], bool],
) -> str:
    param_lower = match.group(1).lower()
    schematic_value = lookup(schematic_parameters, param_lower)
    if schematic_value == "*":
        return _replace_star_param(self, match, param_lower, lookup, allow_star)
    if schematic_value is not None and schematic_value != match.group(0):
        return _follow_inline_alias(
            self,
            schematic_value,
            schematic_parameters,
            system_defaults,
            lookup,
            allow_star,
        )
    project_value = lookup(self.project_parameters, param_lower)
    if project_value:
        if project_value != match.group(0):
            return _follow_inline_alias(
                self,
                project_value,
                schematic_parameters,
                system_defaults,
                lookup,
                allow_star,
            )
        return project_value
    if param_lower in system_defaults:
        return system_defaults[param_lower]
    return match.group(0)


def _replace_star_param(
    self: SubstitutionContext,
    match: re.Match[str],
    param_lower: str,
    lookup: Callable[[dict[str, str], str], str | None],
    allow_star: Callable[[str], bool],
) -> str:
    if allow_star(param_lower) and self.project_parameters:
        project_value = lookup(self.project_parameters, param_lower)
        if project_value:
            return project_value
    if self._paint_ir_staging and param_lower == "modifieddate":
        return match.group(0)
    return "*"


def _is_simple_parameter_reference(text: str) -> bool:
    return (
        text.startswith("=")
        and "=" not in text[1:]
        and ("+" not in text)
        and ("'" not in text)
        and ("\r" not in text)
        and ("\n" not in text)
    )


def _direct_parameter_name(self: SubstitutionContext, text: str) -> str | None:
    if not self._is_simple_parameter_reference(text):
        return None
    name = text[1:].strip()
    if name and (not self._paint_ir_staging or text == f"={name}"):
        return name.lower()
    return None


def _alias_target(self: SubstitutionContext, value: str) -> tuple[str, str] | None:
    """Return ``(lowercase_name, literal_suffix)`` for a simple ``=...`` alias."""
    if not self._is_simple_parameter_reference(value):
        return None
    direct = self._direct_parameter_name(value)
    if direct is not None:
        return direct, ""
    stripped = value[1:].strip()
    if stripped and _SIMPLE_ALIAS_NAME_RE.fullmatch(stripped):
        return stripped.lower(), ""
    leading = _LEADING_PARAM_RE.match(value)
    if leading is not None:
        return leading.group(1).lower(), value[leading.end() :]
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


def _follow_inline_alias(
    self: SubstitutionContext,
    value: str,
    schematic: dict[str, str],
    defaults: dict[str, str],
    lookup: Callable[[dict[str, str], str], str | None],
    allow_star: Callable[[str], bool],
) -> str:
    """Resolve an alias reached from inline token substitution without recursion."""
    if not self._is_simple_parameter_reference(value):
        return value
    active = set(_ACTIVE_ALIASES.get())
    if value.upper() in active:
        raise _AliasLoop
    active.add(value.upper())
    target = _alias_target(self, value)
    if target is None:
        return value
    name, suffix = target
    suffixes = [suffix] if suffix else []
    result, followed = _follow_alias_loop(
        self,
        value,
        name,
        schematic,
        defaults,
        lookup,
        allow_star,
        active,
        suffixes,
    )
    resolved = value if result is None else result
    if suffixes:
        resolved = f"{resolved}{''.join(reversed(suffixes))}"
    unwound = _unwind_aliases(self, resolved, followed)
    if unwound is None:
        return value
    return unwound if unwound != value else value


def _follow_alias_loop(
    self: SubstitutionContext,
    text: str,
    name: str,
    schematic: dict[str, str],
    defaults: dict[str, str],
    lookup: Callable[[dict[str, str], str], str | None],
    allow_star: Callable[[str], bool],
    active: set[str],
    suffixes: list[str],
) -> tuple[str | None, list[str]]:
    followed: list[str] = []
    while True:
        row = _direct_row(self, text, name, schematic, defaults, lookup, allow_star)
        value = row.value if isinstance(row, _Alias) else None
        if value is None or not self._is_simple_parameter_reference(value):
            return _unfollowed_row(self, row, text, followed, active), followed
        if value.upper() in active:
            raise _AliasLoop
        active.add(value.upper())
        followed.append(value)
        target = _alias_target(self, value)
        if target is None:
            return value, followed
        next_name, suffix = target
        if suffix:
            suffixes.append(suffix)
        text, name = value, next_name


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
    target = _alias_target(self, text)
    if target is None or target[1]:
        return None
    name = target[0]
    active = set(_ACTIVE_ALIASES.get())
    suffixes: list[str] = []
    result, followed = _follow_alias_loop(
        self,
        text,
        name,
        schematic,
        defaults,
        lookup,
        allow_star,
        active,
        suffixes,
    )
    if result is not None and suffixes:
        result = f"{result}{''.join(reversed(suffixes))}"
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
        return text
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
        return None if project_value == text else _Alias(project_value)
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


def _project_override(self: SubstitutionContext, name: str) -> str | None:
    for key, value in self.project_parameters.items():
        if key.lower() == name and value:
            return value
    return None


def _paint_ir_system_row_value(
    self: SubstitutionContext, name: str, row_value: str | None
) -> str | None:
    if row_value is not None and name in ("documentname", "modifieddate"):
        value = self._paint_ir_star_parameter(name)
        return None if value == "*" else value
    if row_value == "" and name in ("currentdate", "currenttime"):
        override = _project_override(self, name)
        if override is not None:
            return override
        value = self._paint_ir_star_parameter(name)
        return None if value == "*" else value
    return None


def _paint_ir_special_value(
    self: SubstitutionContext, name: str, row_value: str | None
) -> str | None:
    """Altium's special strings that win over a document row, for a whole
    "=Name" text in paint (inline tokens keep their existing rules).

    - Item special strings and DocumentFullPathAndName use an explicit
      project parameter when supplied, otherwise Altium's free-document text.
    - Altium's version-control revision strings: with no version control
      manager and no resolver value these read "Not in version control".
    - Altium's document parameter override: a same-named document row of
      DocumentName or ModifiedDate (or an empty CurrentDate/CurrentTime row)
      shows the runtime value rather than staying literal.
    """
    if not self._paint_ir_staging:
        return None
    item = _ITEM_SPECIAL_STRINGS.get(name)
    if item is not None:
        return _project_override(self, name) or f"{item} not interpreted"
    if name == "documentfullpathandname" and self.document_path:
        override = _project_override(self, name)
        if override is not None:
            return override
        from .altium_schdoc import _display_document_path

        return _display_document_path(self.document_path)
    if name in _VCS_SPECIAL_STRINGS:
        return _project_override(self, name) or "Not in version control"
    return _paint_ir_system_row_value(self, name, row_value)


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
