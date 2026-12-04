"""Direct ordinary component fields in their placed native document frame."""

from __future__ import annotations

from dataclasses import dataclass, replace
import re
from collections.abc import Mapping, Sequence

from altium_monkey._sch_managed_defaults import TEXT_COLOR
from altium_monkey._sch_managed_numeric import unchecked_i32
from altium_monkey.altium_record_sch__designator import AltiumSchDesignator
from altium_monkey.altium_record_sch__parameter import AltiumSchParameter
from altium_monkey.altium_sch_enums import TextJustification
from altium_monkey._sch_paint_source_context import _PaintSourceContext, modify_color
from altium_monkey.altium_text_semantics import altium_name_key

from ._errors import SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_label import LabelPainter
from ._producer_symbol_text import (
    _AMBIENT_PARAMETER_NAMES,
    PreparedSymbolText,
    emit_symbol_text,
)


@dataclass(frozen=True, slots=True)
class PreparedField:
    """Detached ordinary field facts, retaining its actual source identity."""

    source: AltiumSchParameter
    text: str
    font_id: int
    color: int
    native_location: tuple[int, int]
    superscript: str | None = None
    superscript_background: int | None = None
    justification: int = 0
    turn: int = 0


def prepare_owned_field(
    source: AltiumSchParameter, context: _PaintSourceContext
) -> PreparedField | None:
    """Resolve a visible plain field without measuring or changing it."""
    _require_plain_field(source)
    text = _ordinary_display_text(source, context)
    return _prepared_field(source, text)


def prepare_owned_project_field(
    source: AltiumSchParameter,
    context: _PaintSourceContext,
    *,
    part_suffix: str,
    document_context: _PaintSourceContext | None = None,
) -> PreparedField | None:
    """Snapshot the actual selected project's ordinary source field display."""
    override = context._parameter_render_overrides.get(id(source))
    if override is not None:
        _require_field_source(source)
        if override.use_variant_style:
            raise SchPaintRenderError(
                "render", "unsupported_direct_component_field_variant_style"
            )
        return _prepared_field(
            source, source._display_text(context), allow_unresolved=True
        )
    evaluated = _project_formula_field(source, document_context)
    if evaluated is not None:
        return evaluated
    if type(source) is AltiumSchParameter and altium_name_key(source.name) not in (
        "COMMENT",
        "VALUE",
    ):
        return _prepare_named_project_field(source, context, document_context)
    if type(source) is AltiumSchParameter and altium_name_key(source.name) == "VALUE":
        _require_field_source(source)
    else:
        _require_plain_field(source)
    if isinstance(source, AltiumSchDesignator):
        return _prepare_project_designator(source, context, part_suffix)
    return _prepared_project_field(source, context)


def _project_formula_field(
    source: AltiumSchParameter, document_context: _PaintSourceContext | None
) -> PreparedField | None:
    """A project-path formula field through Altium's evaluator, if it applies."""
    if (
        type(source) is not AltiumSchParameter
        or not source.text.startswith("=")
        or document_context is None
    ):
        return None
    evaluated = project_formula_display(source, source.text, document_context)
    if evaluated is None:
        return None
    _require_field_source(source)
    return _prepared_field(source, evaluated, allow_unresolved=True)


def _prepare_project_designator(
    source: AltiumSchDesignator, context: _PaintSourceContext, part_suffix: str
) -> PreparedField | None:
    from altium_monkey.altium_schdoc import AltiumSchDoc
    from altium_monkey.altium_record_sch__component import AltiumSchComponent

    owner = context._source_admission.parent(source)
    if not isinstance(owner, AltiumSchComponent):
        raise SchPaintRenderError("render", "unsupported_direct_component_field")
    keys = AltiumSchDoc._component_designator_override_keys(owner, source)
    override = next(
        (
            context.designator_text_overrides[key]
            for key in keys
            if key in context.designator_text_overrides
        ),
        None,
    )
    logical = _project_display_text(source.text, context) + part_suffix
    # Compiled naming retains a source formula until its actual variant
    # parameter context is available. Resolved physical names stay literal.
    text = (
        _project_display_text(override, context)
        if override is not None and override == source.text
        else override
    )
    if text is None:
        text = logical
    superscript = AltiumSchDoc._designator_superscript(context, keys, logical, text)
    return _prepared_designator_field(source, text, context, keys, superscript)


def _prepared_project_field(
    source: AltiumSchParameter, context: _PaintSourceContext
) -> PreparedField | None:
    _project_display_text(source.text, context)
    # Altium's label value calculation restores an empty source formula
    # under ReplaceEmptyValueWithName; the field painter applies its brush.
    return _prepared_field(source, source._display_text(context), allow_unresolved=True)


def _project_display_text(text: str, context: _PaintSourceContext) -> str:
    if not text.startswith("="):
        return text
    # Qualify the existing identifier/string concatenation evaluator; unknown
    # provider and expression families remain explicit unsupported visuals.
    operand = r"(?:'[^']*'|[^\W\d]\w*)"
    expression = text[1:].strip()
    # A direct name with spaces names one parameter in a free document too:
    # Altium draws "=Manufacturer Part Number" as that parameter's value
    # (Altium capture).
    direct_name = context._direct_parameter_name(text)
    if direct_name is not None and re.fullmatch(
        r"[A-Za-z_][A-Za-z0-9_]*(?: +[A-Za-z_][A-Za-z0-9_]*)+", expression
    ):
        value = _named_project_value(context, direct_name)
        if value not in (None, "", "*"):
            _require_project_formula_operands((direct_name,), context)
            return context.substitute_parameters(text) or text
    if re.fullmatch(rf"{operand}(?:\s*\+\s*{operand})*", expression) is None:
        raise SchPaintRenderError(
            "render", "unsupported_direct_component_field_display"
        )
    _require_project_formula_operands(re.findall(operand, expression), context)
    return context.substitute_parameters(text) or text


def _require_project_formula_operands(
    tokens: Sequence[str], context: _PaintSourceContext
) -> None:
    actual = {
        altium_name_key(key): value for key, value in context.project_parameters.items()
    } | {altium_name_key(key): value for key, value in context.parameters.items()}
    for token in tokens:
        _require_project_formula_operand(token, len(tokens), actual)


def _require_project_formula_operand(
    token: str, count: int, actual: Mapping[str, str]
) -> None:
    if token.startswith("'"):
        return
    name = altium_name_key(token)
    if name in (
        _AMBIENT_PARAMETER_NAMES
        | {"CURRENTFOOTPRINT", "CALCULATEFORMULA", "DESCRIPTION"}
    ):
        raise SchPaintRenderError(
            "render", "unsupported_direct_component_field_display"
        )
    # Altium's expression variable preserves a missing Value as '=Value' inside
    # compounds. The finite evaluator needs a real binding for that branch.
    if count > 1 and name == "VALUE" and "VALUE" not in actual:
        raise SchPaintRenderError(
            "render", "unsupported_direct_component_field_display"
        )
    value = actual.get(name)
    if value is not None and value.startswith("="):
        # Retain owner shadowing without treating an unqualified owner alias
        # as an absent key that reveals a lower-priority provider.
        raise SchPaintRenderError(
            "render", "unsupported_direct_component_field_display"
        )


def _prepare_named_project_field(
    source: AltiumSchParameter,
    context: _PaintSourceContext,
    document_context: _PaintSourceContext | None,
) -> PreparedField | None:
    _require_field_source(source)
    if altium_name_key(source.name) in _AMBIENT_PARAMETER_NAMES | {"RULE"}:
        raise SchPaintRenderError(
            "render", "unsupported_direct_component_field_display"
        )
    display = _named_project_context(source, context, document_context)
    return _prepared_field(source, source._display_text(display), allow_unresolved=True)


def _named_project_context(
    source: AltiumSchParameter,
    context: _PaintSourceContext,
    document_context: _PaintSourceContext | None,
) -> _PaintSourceContext:
    if "=" not in source.text:
        return context
    name = context._direct_parameter_name(source.text)
    if name is None or altium_name_key(name) in _AMBIENT_PARAMETER_NAMES:
        raise SchPaintRenderError(
            "render", "unsupported_direct_component_field_display"
        )
    if _active_self_document_context(source, name, context, document_context):
        assert document_context is not None
        return document_context
    _require_project_formula_operands((name,), context)
    # SchLabel's owner level precedes document/project parameters. Retain the
    # actual contexts separately; no missing key receives a synthetic provider.
    for candidate in (context, document_context):
        if candidate is None:
            continue
        value = _named_project_value(candidate, name)
        if value is None:
            continue
        if "=" in value and context._direct_parameter_name(value) is None:
            raise SchPaintRenderError(
                "render", "unsupported_direct_component_field_display"
            )
        return candidate
    # An absent ordinary identifier keeps the original formula, rather than
    # requiring a synthetic value/provider to render the native empty state.
    return context


def _active_self_document_context(
    source: AltiumSchParameter,
    name: str,
    context: _PaintSourceContext,
    document_context: _PaintSourceContext | None,
) -> bool:
    from altium_monkey.altium_record_sch__component import AltiumSchComponent
    from altium_monkey.altium_schdoc import AltiumSchDoc

    if (
        document_context is None
        or not context._paint_ir_staging
        or not document_context._paint_ir_staging
        or context.options is not document_context.options
        or not context.options.substitute_parameters
        or context._compiled_project
        or document_context._compiled_project
        or context._parameter_render_overrides
        or document_context._parameter_render_overrides
        or context._source_admission is not document_context._source_admission
        or not source.name.isascii()
        or altium_name_key(source.name) != altium_name_key(name)
        or _named_project_value(context, name) != source.text
    ):
        return False
    admission = context._source_admission
    parents = admission.parent_by_source_id
    if parents is None or id(source) not in parents or not admission.admits(source):
        return False
    owner = parents[id(source)]
    if (
        type(owner) is not AltiumSchComponent
        or id(owner) not in parents
        or parents[id(owner)] is not None
        or not admission.admits(owner)
    ):
        return False
    parameters = AltiumSchDoc._component_render_parameters(owner, admission)
    winning: AltiumSchParameter | None = None
    for parameter in parameters:
        if type(parameter) is not AltiumSchParameter or parameter.is_image_parameter:
            continue
        if not parameter.name.isascii():
            return False
        if altium_name_key(parameter.name) == altium_name_key(name):
            winning = parameter
    if winning is not source:
        return False
    # Native level-5 lookup skips this calculating expression. Once it reaches
    # level 2, subsequent aliases search at levels <=4, without owner level 5.
    _require_active_self_document_alias(name, document_context)
    return True


def _require_active_self_document_alias(
    name: str, context: _PaintSourceContext
) -> None:
    from pathlib import Path

    if any(not key.isascii() for key in context.parameters) or len(
        {altium_name_key(key) for key in context.parameters}
    ) != len(context.parameters):
        raise SchPaintRenderError(
            "render", "unsupported_direct_component_field_display"
        )
    seen: set[str] = set()
    followed_alias = False
    while name not in seen:
        if not name.isascii():
            break
        seen.add(name)
        value = _named_document_or_project_value(context, name)
        if (
            name == "modifieddate"
            and value == "*"
            and context._prepared_modified_date is None
            and context.document_path is not None
            and Path(context.document_path).is_file()
        ):
            # Reuse the current path-backed display getter, not captured text.
            return
        if altium_name_key(name) in _AMBIENT_PARAMETER_NAMES | {
            "CURRENTFOOTPRINT",
            "CALCULATEFORMULA",
            "DESCRIPTION",
            "RULE",
        } or value in (None, "", "*"):
            break
        if "=" not in value:
            return
        alias = context._direct_parameter_name(value)
        if alias is None or followed_alias:
            break
        followed_alias = True
        name = alias
    raise SchPaintRenderError("render", "unsupported_direct_component_field_display")


# SpecialVcsParameters display names (level 4 special strings).
_VCS_NAMES = frozenset(
    {
        "VERSIONCONTROL_REVNUMBER",
        "VERSIONCONTROL_REVNUMBERSHORT",
        "VERSIONCONTROL_PROJFOLDERREVNUMBER",
        "VERSIONCONTROL_PROJFOLDERREVNUMBERSHORT",
    }
)
# Document rows whose value Altium's parameter override lookup replaces.
_SYSTEM_ROWS = frozenset({"MODIFIEDDATE", "DOCUMENTNAME", "CURRENTDATE"})


def project_formula_display(
    source: object, formula: str, document_context: _PaintSourceContext
) -> str | None:
    """Altium's formula evaluator on the compiled project path.

    Twin of Rust ``prepared_formula``/``owner_formula``: owner parameters
    (level 5, the receiver itself being calculated), special strings (4),
    document rows (2; an empty or ``*`` row shows the project's value under
    ShowRecursiveParametersInIPP) and project parameters (0), as Altium's
    captures show. Returns None for grammar the evaluator does not calculate.
    """
    from altium_monkey._sch_formula_evaluator import (
        DOCUMENT,
        OBJECT,
        PROJECT,
        SPECIAL,
        calculate_formula,
    )

    if not document_context._compiled_project:
        return None
    owned = _owner_level_values(source, document_context)
    document = {
        key.upper(): value for key, value in document_context.parameters.items()
    }
    project = {
        key.upper(): value for key, value in document_context.project_parameters.items()
    }

    def lookup(name: str, level: int) -> str | None:
        key = name.upper()
        if level == OBJECT:
            return owned.get(key)
        if level == SPECIAL:
            return _project_special(key, document, project, document_context)
        if level == DOCUMENT:
            value = document.get(key)
            if value is not None and (value == "" or value.strip() == "*"):
                return project.get(key, value)
            return value
        if level == PROJECT:
            return project.get(key)
        return None

    seed = (
        ((source.name.upper(), OBJECT),)
        if isinstance(source, AltiumSchParameter)
        else ()
    )
    result = calculate_formula(formula[1:], lookup, active=seed)
    if result.kind == "unsupported":
        return None
    if result.kind == "too_deep":
        # Drawn as its own text past the nesting depth, and reported.
        document_context._formulas_too_deep.append(source)
    if result.kind == "value" and result.value:
        return result.value
    if result.kind == "name_error":
        return result.value
    # Missing, empty, recursive or too deep: the field shows its own text.
    return formula


def _owner_level_values(source: object, context: _PaintSourceContext) -> dict[str, str]:
    from altium_monkey.altium_record_sch__component import AltiumSchComponent
    from altium_monkey.altium_schdoc import AltiumSchDoc

    admission = context._source_admission
    owners: list[object] = []
    owner = admission.parent(source)
    while owner is not None:
        owners.append(owner)
        owner = admission.parent(owner)
    values: dict[str, str] = {}
    # FillObjectParameters walks outermost first; an inner owner replaces.
    for owner in reversed(owners):
        children = (
            AltiumSchDoc._component_render_parameters(owner, admission)
            if isinstance(owner, AltiumSchComponent)
            else [
                child
                for child in admission.children(owner, ())
                if isinstance(child, AltiumSchParameter)
            ]
        )
        for child in children:
            if not child.is_image_parameter:
                values[child.name.upper()] = child.text
    return values


def _project_special(
    key: str,
    document: Mapping[str, str],
    project: Mapping[str, str],
    context: _PaintSourceContext,
) -> str | None:
    if key == "VARIANTNAME":
        return "[No Variations]"
    if key in _VCS_NAMES:
        return project.get(key) or "Not in version control"
    if key in _SYSTEM_ROWS and key in document:
        value = context._paint_ir_star_parameter(key.lower())
        return None if value == "*" else value
    return None


def _named_project_value(context: _PaintSourceContext, name: str) -> str | None:
    for key, value in context.parameters.items():
        if key.lower() == name:
            return value
    return None


def _named_document_or_project_value(
    context: _PaintSourceContext, name: str
) -> str | None:
    value = _named_project_value(context, name)
    if value not in (None, "", "*"):
        return value
    for key, project_value in context.project_parameters.items():
        if key.lower() == name and project_value:
            return project_value
    return value


def prepare_owned_public_field(
    source: AltiumSchParameter,
    context: _PaintSourceContext,
    *,
    part_suffix: str,
    document_context: _PaintSourceContext | None = None,
) -> PreparedField | None:
    """Resolve actual ordinary public inputs without selecting compiled state."""
    if type(source) is AltiumSchParameter and altium_name_key(source.name) != "COMMENT":
        return _prepare_named_project_field(source, context, document_context)
    _require_plain_field(source)
    if not isinstance(source, AltiumSchDesignator):
        _project_display_text(source.text, context)
        text = source._display_text(context)
        return _prepared_field(
            source,
            text,
            allow_unresolved=_terminal_missing_value_field(source, context, text),
        )
    from altium_monkey.altium_schdoc import AltiumSchDoc
    from altium_monkey.altium_record_sch__component import AltiumSchComponent

    owner = context._source_admission.parent(source)
    if not isinstance(owner, AltiumSchComponent):
        raise SchPaintRenderError("render", "unsupported_direct_component_field")
    keys = AltiumSchDoc._component_designator_override_keys(owner, source)
    # Presence selects the caller's value even when it intentionally suppresses
    # the field. Only an absent override receives the native multipart suffix.
    text = next(
        (
            context.designator_text_overrides[key]
            for key in keys
            if key in context.designator_text_overrides
        ),
        None,
    )
    if text is None:
        _project_display_text(source.text, context)
        text = (
            AltiumSchDoc._logical_designator_display(
                source, context, context.parameters
            )
            + part_suffix
        )
    return _prepared_field(source, text)


def _terminal_missing_value_field(
    source: AltiumSchParameter, context: _PaintSourceContext, text: str
) -> bool:
    """Retain the exact native Value spelling in a proved ordinary root scope."""
    from altium_monkey.altium_record_sch__component import AltiumSchComponent

    if (
        source.text != "=Value"
        or text != "=Value"
        or not context._paint_ir_staging
        or not context.options.substitute_parameters
        or not context.options.replace_empty_value_with_name
        or context._compiled_project
        or context._parameter_render_overrides
    ):
        return False
    parents = context._source_admission.parent_by_source_id
    if parents is None or id(source) not in parents:
        return False
    owner = parents[id(source)]
    if (
        type(owner) is not AltiumSchComponent
        or id(owner) not in parents
        or parents[id(owner)] is not None
    ):
        return False
    # Actual owner/document values already share parameters; the supplied
    # project map is separate. A present empty/star/alias is not a name miss.
    return not any(
        altium_name_key(name) == "VALUE"
        for values in (context.parameters, context.project_parameters)
        for name in values
    )


def _prepared_designator_field(
    source: AltiumSchDesignator,
    text: str,
    context: _PaintSourceContext,
    keys: tuple[str, ...],
    superscript: str | None = None,
) -> PreparedField | None:
    field = _prepared_field(source, text, allow_unresolved=True)
    superscript = superscript or next(
        (
            context._designator_superscripts[key]
            for key in keys
            if key in context._designator_superscripts
        ),
        None,
    )
    if field is None or not superscript:
        return field
    return replace(
        field,
        superscript=superscript,
        superscript_background=context.sheet_area_color,
    )


def _prepared_field(
    source: AltiumSchParameter, text: str, *, allow_unresolved: bool = False
) -> PreparedField | None:
    if text.startswith("=") and not allow_unresolved:
        raise SchPaintRenderError(
            "render", "unsupported_direct_component_field_display"
        )
    if not text or text == "<no parameter>":
        return None
    return PreparedField(
        source,
        text,
        source.font_id,
        TEXT_COLOR if source.color is None else source.color,
        (
            round(source.location.x_mils * 10_000),
            round(source.location.y_mils * 10_000),
        ),
        justification=int(source.justification),
        turn=int(source.orientation),
    )


def emit_owned_field(
    builder: SceneBuilder, field: PreparedField, labels: LabelPainter
) -> None:
    """Paint in the shared document font chronology, without eager priming."""
    displayed = _field_display_color(field, labels)
    if displayed is None:
        return
    field = displayed
    if field.turn != 0 or field.justification != TextJustification.BOTTOM_LEFT:
        if field.superscript is not None:
            raise SchPaintRenderError(
                "render", "unsupported_direct_component_field_layout"
            )
        emit_symbol_text(
            builder,
            PreparedSymbolText(
                field.source,
                field.text,
                field.font_id,
                field.color,
                field.native_location,
                field.turn,
                field.justification,
            ),
            labels,
        )
        return
    if field.superscript is not None:
        _emit_superscript_field(builder, field, labels)
        return
    labels.check_output(builder, field.text, field.font_id, field.color)
    _, height = labels.measure(field.text, field.font_id)
    # Altium's label bounding rectangle uses rounded native extents. For a
    # horizontal bottom-left field its justified corner is the source point;
    # Altium's text alignment then adds the unrounded height.
    x, y = field.native_location
    labels.draw(
        builder,
        field.text,
        field.font_id,
        (x, y + height),
        field.color,
    )


def _emit_superscript_field(
    builder: SceneBuilder, field: PreparedField, labels: LabelPainter
) -> None:
    if field.superscript_background is None or field.superscript is None:
        raise SchPaintRenderError("render", "unsupported_direct_designator_superscript")
    labels.check_output(builder, field.text, field.font_id, field.color)
    identifier = labels.superscript_font(field.font_id)
    wrapped = f"({field.superscript})"
    color = modify_color(70, field.color, field.superscript_background)
    labels.check_output(builder, wrapped, identifier, color)
    width, height = labels.measure(field.text, field.font_id)
    super_width, super_height = labels.measure(field.superscript, identifier)
    _, wrapped_height = labels.measure(wrapped, identifier)
    x, y = field.native_location
    labels.draw(builder, field.text, field.font_id, (x, y + height), field.color)
    # Bounds round extents; the positioning helper truncates its unwrapped
    # measurement, then Bottom alignment adds the wrapped raw float height.
    right = unchecked_i32(unchecked_i32(round(width) + 200_000) + round(super_width))
    super_x = unchecked_i32(unchecked_i32(x + right) - int(super_width))
    super_y = unchecked_i32(unchecked_i32(y + round(height)) - int(super_height))
    labels.draw(
        builder, wrapped, identifier, (super_x, super_y + wrapped_height), color
    )


def _require_plain_field(source: AltiumSchParameter) -> None:
    _require_field_source(source)
    # Altium's parameter display string resolves recognized system names
    # before its literal text. Only the admitted bound Comment slot is plain.
    if (
        not isinstance(source, AltiumSchDesignator)
        and altium_name_key(source.name) != "COMMENT"
    ):
        raise SchPaintRenderError(
            "render", "unsupported_direct_component_field_display"
        )


def _require_field_source(source: AltiumSchParameter) -> None:
    if type(source) not in (AltiumSchParameter, AltiumSchDesignator):
        raise SchPaintRenderError("render", "unsupported_direct_component_field")
    if source.is_hidden or source.is_image_parameter:
        raise SchPaintRenderError("render", "unsupported_direct_component_field")
    # SchLabel implements the full native justification grid for every turn.
    # The ordinary request preserves DisplayStringsAsRotated's true default.
    if int(source.orientation) not in range(4) or int(
        source.justification
    ) not in range(9):
        raise SchPaintRenderError("render", "unsupported_direct_component_field_layout")


def _ordinary_display_text(
    source: AltiumSchParameter, context: _PaintSourceContext
) -> str:
    if isinstance(source, AltiumSchDesignator):
        return source.text
    if "=" in source.text and not source.text.startswith("="):
        raise SchPaintRenderError(
            "render", "unsupported_direct_component_field_display"
        )
    if source.text.startswith("="):
        # This ordinary branch admits actual literal owner parameters only.
        # Project, physical, special-string and compound display need their
        # own accepted context, rather than a default or guessed value here.
        name = context._direct_parameter_name(source.text)
        if name is None or name not in context.parameters:
            raise SchPaintRenderError(
                "render", "unsupported_direct_component_field_display"
            )
        value = context.parameters[name]
        if not value or value == "*" or "=" in value:
            raise SchPaintRenderError(
                "render", "unsupported_direct_component_field_display"
            )
    return source._display_text(context)


def _field_display_color(
    field: PreparedField, labels: LabelPainter
) -> PreparedField | None:
    if not field.text.startswith("="):
        return field
    # Altium's parameter drawing selects the preference brush after
    # child override colors and omits unresolved value text for metafiles.
    if labels.is_metafile:
        return None
    if labels.empty_value_text_color is None:
        raise SchPaintRenderError("render", "missing_empty_value_text_color")
    return replace(field, color=labels.empty_value_text_color)
