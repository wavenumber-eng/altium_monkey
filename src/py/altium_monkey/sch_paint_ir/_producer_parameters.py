"""Prepare ordinary detached and public-compatible source display values."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass

from altium_monkey import _sch_parameter_substitution as substitution
from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey.altium_record_sch__component import AltiumSchComponent
from altium_monkey.altium_record_sch__label import AltiumSchLabel
from altium_monkey.altium_record_sch__parameter import AltiumSchParameter
from altium_monkey.altium_record_sch__text_frame import AltiumSchTextFrame
from altium_monkey.altium_schdoc import AltiumSchDoc, _apply_sheet_parameter_overrides
from altium_monkey.altium_text_semantics import altium_name_key

from ._errors import SchPaintRenderError
from ._producer_textframe import _formula_tokens, _formula_value
from .._prepared_graphics_metadata import CapturedModifiedDate


@dataclass(frozen=True, slots=True)
class ParameterEntry:
    name: str
    value: str
    level: int


@dataclass(frozen=True, slots=True)
class NativeDetachedParameters:
    """Select the ordinary detached request's fresh-free provider semantics."""


@dataclass(frozen=True, slots=True)
class PublicOrdinaryParameters:
    """Carry actual public options and inputs without selecting native levels."""

    options: substitution.SubstitutionOptions
    project_parameters: dict[str, str] | None = None
    document_path: str | None = None
    modified_date: CapturedModifiedDate | None = None


type ParameterRequest = NativeDetachedParameters | PublicOrdinaryParameters


@dataclass(slots=True)
class _PublicDisplay:
    options: substitution.SubstitutionOptions
    parameters: dict[str, str]
    project_parameters: dict[str, str]
    document_path: str | None
    native_fallbacks: Callable[[], Collection[str]]
    modified_date: CapturedModifiedDate | None = None
    _paint_ir_staging: bool = True

    def _paint_ir_schematic_parameters(self) -> dict[str, str]:
        return substitution._paint_ir_schematic_parameters(self)

    def substitute_parameters(self, text: str) -> str:
        return substitution.substitute_parameters(
            self, text, native_fallbacks=self.native_fallbacks
        )

    @staticmethod
    def _is_simple_parameter_reference(text: str) -> bool:
        return substitution._is_simple_parameter_reference(text)

    def _direct_parameter_name(self, text: str) -> str | None:
        return substitution._direct_parameter_name(self, text)

    def _substitute_parameter_alias(self, value: str) -> str:
        return substitution._substitute_parameter_alias(self, value)

    def _substitute_direct_parameter(
        self,
        text: str,
        schematic: dict[str, str],
        defaults: dict[str, str],
        lookup: Callable[[dict[str, str], str], str | None],
        allow_star: Callable[[str], bool],
    ) -> str | None:
        return substitution._substitute_direct_parameter(
            self, text, schematic, defaults, lookup, allow_star
        )

    def _substitute_direct_star_parameter(
        self,
        name: str,
        lookup: Callable[[dict[str, str], str], str | None],
        allow_star: Callable[[str], bool],
    ) -> str:
        return substitution._substitute_direct_star_parameter(
            self, name, lookup, allow_star
        )

    def _paint_ir_star_parameter(self, name: str) -> str:
        if name == "modifieddate" and self.modified_date is not None:
            return self.modified_date.get_value()
        from altium_monkey import _sch_paint_source_context as renderer

        return substitution._paint_ir_star_parameter(
            self,
            name,
            now=lambda: renderer.datetime.now(),
            basename=lambda path: renderer.Path(path).name,
        )

    @staticmethod
    def _document_modified_date_parameter(document_path: str) -> str:
        from altium_monkey import _sch_paint_source_context as renderer

        return substitution._document_modified_date_parameter(
            document_path,
            # Altium's last write time lookup reads the UTC write time
            # (Altium capture).
            read_modified=lambda path: renderer.datetime.fromtimestamp(
                renderer.Path(path).stat().st_mtime, tz=renderer.timezone.utc
            ),
        )


@dataclass(frozen=True, slots=True)
class OrdinaryParameters:
    """Retain native levels separately from public substitution dispatch."""

    entries: tuple[ParameterEntry, ...]
    admission: _SourceAdmission
    public: _PublicDisplay | None = None

    def lookup(
        self, name: str, start_level: int, additional: tuple[ParameterEntry, ...] = ()
    ) -> str | None:
        key = altium_name_key(name)
        selected: ParameterEntry | None = None
        for entry in (*self.entries, *additional):
            if entry.level > start_level or altium_name_key(entry.name) != key:
                continue
            if selected is None or entry.level >= selected.level:
                selected = entry
        return None if selected is None else selected.value

    def label_entries(self, source: AltiumSchLabel) -> tuple[ParameterEntry, ...]:
        owners: list[object] = []
        owner = self.admission.parent(source)
        while owner is not None:
            owners.append(owner)
            owner = self.admission.parent(owner)
        entries = [
            ParameterEntry(child.name, child.text, 5)
            for owner in reversed(owners)
            for child in self.admission.children(owner, ())
            if isinstance(child, AltiumSchParameter)
        ]
        owner = self.admission.parent(source)
        if isinstance(owner, AltiumSchComponent):
            # The current model requires its real PCBLIB supplier; do not infer
            # an ancestor's footprint or use a source field as provider state.
            raise SchPaintRenderError("render", "unsupported_direct_label_footprint")
        entries.append(ParameterEntry("CurrentFootprint", "No Footprint Defined", 5))
        return tuple(entries)

    def label_display(self, source: AltiumSchLabel) -> str | None:
        if self.public is not None:
            text = self.public.substitute_parameters(source.text)
            # Altium's label value calculation restores the source formula
            # under Altium's default preferences' replace-empty-value-with-name setting.
            return source.text if not text and source.text.startswith("=") else text
        # Literal-only native labels do not manufacture the preference which
        # controls replacement of an empty resolved value with its name.
        return None

    def textframe_display(self, source: AltiumSchTextFrame) -> str:
        original = AltiumSchTextFrame._restore_managed_line_endings(source.text)
        if self.public is not None:
            return _public_textframe_display(self.public, _numeric_tokens(original))
        text, offset = original, 0
        for token in _formula_tokens(original):
            replacement = self._native_token(token)
            if not replacement:
                continue
            index = text.find(token, offset)
            if index >= 0:
                text = text[:index] + replacement + text[index + len(token) :]
                offset = index + len(replacement)
        return text or original

    def _native_token(self, token: str) -> str:
        if token.startswith("/"):
            return _formula_value(token, {})
        expression = token[1:]
        value = self.lookup(expression, 4)
        parameters = {} if value is None else {altium_name_key(expression): value}
        # Resolve this identifier from its native level, then retain the same
        # grammar, recursion refusal and managed empty-token behavior.
        return _formula_value(token, parameters)


def _public_textframe_display(public: _PublicDisplay, text: str) -> str:
    if "\r" not in text and "\n" not in text and text.startswith("="):
        stripped = text.rstrip(" ")
        trailing = text[len(stripped) :]
        if trailing:
            return public.substitute_parameters(stripped) + trailing
    return public.substitute_parameters(text)


def _numeric_tokens(original: str) -> str:
    """Calculate the frame's formula tokens that read as numbers.

    Altium's expression variable: a name no level holds that reads as a number
    keeps its own text, and DataTable.Compute calculates it
    ("PWREN# =1" is captured "PWREN# 1"). Names are
    substituted afterwards as before.
    """
    from altium_monkey._sch_formula_evaluator import MISSING, evaluate_expression

    text, offset = original, 0
    for token in _formula_tokens(original):
        body = token[1:]
        if not token.startswith("=") or not body or not body.isascii():
            continue
        if not body.isalnum() or not body[0].isdigit():
            continue
        result = evaluate_expression(body, lambda _name: MISSING)
        if result.kind != "value" or not result.value:
            continue
        index = text.find(token, offset)
        if index >= 0:
            text = text[:index] + result.value + text[index + len(token) :]
            offset = index + len(result.value)
    return text


def prepare_ordinary_parameters(
    document: AltiumSchDoc,
    admission: _SourceAdmission,
    request: ParameterRequest | None,
    project_parameters: dict[str, str] | None,
    *,
    sheet_parameter_overrides: Mapping[str, str] | None = None,
) -> OrdinaryParameters:
    document_parameters = tuple(document._document_parameters())
    if isinstance(request, PublicOrdinaryParameters):
        return OrdinaryParameters(
            (),
            admission,
            _prepare_public_display(
                document_parameters,
                request,
                sheet_parameter_overrides=sheet_parameter_overrides,
            ),
        )
    project = () if project_parameters is None else tuple(project_parameters.items())
    entries = (
        *(ParameterEntry(name, value, 0) for name, value in project),
        *(
            ParameterEntry(source.name, source.text, 2)
            for source in document_parameters
        ),
        # This is the explicit detached fresh-free request contract, not an
        # assertion about historical or current Altium workspace state.
        ParameterEntry("VariantName", "[No Variations]", 4),
    )
    return OrdinaryParameters(entries, admission)


def _prepare_public_display(
    sources: tuple[AltiumSchParameter, ...],
    request: PublicOrdinaryParameters,
    *,
    sheet_parameter_overrides: Mapping[str, str] | None = None,
) -> _PublicDisplay:
    # Read the live fallback binding only at the algorithm's membership site.
    # This semantic route does not construct a renderer or its work budgets.
    from altium_monkey import _sch_paint_source_context as renderer

    parameters = {source.name: source.text for source in sources}
    _apply_sheet_parameter_overrides(parameters, sheet_parameter_overrides)
    return _PublicDisplay(
        request.options,
        parameters,
        request.project_parameters or {},
        request.document_path,
        lambda: renderer.NATIVE_SYSTEM_STAR_PROJECT_FALLBACKS,
        request.modified_date,
    )
