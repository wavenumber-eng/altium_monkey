"""Deterministic SVG adapter for validated schematic Paint IR."""

from __future__ import annotations

import logging

from html import escape

import base64
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

import rfc8785

if TYPE_CHECKING:
    import skia

from ..altium_windows_gdiplus import get_gdiplus_text_outline
from ._adornments import is_editor_hotspot, is_sheet_editor_grid
from ._errors import SchPaintLimitError, SchPaintRenderError
from ._diagnostics import SchPaintDiagnostic
from ._model import SchPaintCommand, SchPaintIR, SchPaintSourceLink
from ._raster_skia import SkiaRasterSurface
from ._svg_stroke import (
    SvgStrokeBudget,
    _derived_radius,
    stroke_arc,
    stroke_ellipse,
    stroke_lines,
    stroke_polygons,
    stroke_rounded_rectangle,
)


type _Affine = tuple[float, float, float, float, float, float]
type _Point = tuple[float, float]
type _Rect = tuple[float, float, float, float]
_IDENTITY: _Affine = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_BACKGROUND = re.compile(r"^#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$")
_PLAIN_CSS_FAMILY = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*(?: [A-Za-z0-9_-]+)*$")
_INVALID_XML_CHARACTER = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]"
)
_CSS_PIXELS_PER_MIL = 96.0 / 1000.0


@dataclass(frozen=True, slots=True)
class SchPaintSvgOptions:
    """Output-only SVG options; default size uses 96 CSS pixels per inch."""

    width_px: float | None = None
    height_px: float | None = None
    viewport_mil: _Rect | None = None
    padding_mil: float = 0.0
    background: str | None = None
    include_xml_declaration: bool = True
    include_view_box: bool = True
    wrap_components: bool = False
    include_group_metadata: bool = False
    include_editor_grid: bool = False
    include_editor_hotspots: bool = False
    text_mode: Literal["text", "paths"] = "text"
    text_path_backend: Literal["harfbuzz", "gdiplus"] = "harfbuzz"
    outline_font_families: tuple[str, ...] = ()
    polygon_text_tolerance_mil: float = 0.5
    embed_bundled_fallback_fonts: bool = False

    def __post_init__(self) -> None:
        for name in (
            "include_xml_declaration",
            "include_view_box",
            "wrap_components",
            "include_group_metadata",
            "include_editor_grid",
            "include_editor_hotspots",
            "embed_bundled_fallback_fonts",
        ):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a bool")
        _validate_positive(self.width_px, "width_px")
        _validate_positive(self.height_px, "height_px")
        _validate_nonnegative(self.padding_mil, "padding_mil")
        _validate_positive(
            self.polygon_text_tolerance_mil, "polygon_text_tolerance_mil"
        )
        if self.viewport_mil is not None:
            object.__setattr__(
                self, "viewport_mil", _validate_viewport(self.viewport_mil)
            )
        if self.background is not None:
            object.__setattr__(
                self, "background", _normalize_background(self.background)
            )
        _validate_text_outline_options(self)


def _validate_text_outline_options(options: SchPaintSvgOptions) -> None:
    if options.text_mode not in {"text", "paths"}:
        raise ValueError("text_mode must be 'text' or 'paths'")
    if options.text_path_backend not in {"harfbuzz", "gdiplus"}:
        raise ValueError("text_path_backend must be 'harfbuzz' or 'gdiplus'")
    if not isinstance(options.outline_font_families, tuple) or any(
        not isinstance(family, str) or not family.strip()
        for family in options.outline_font_families
    ):
        raise ValueError("outline_font_families must contain nonempty names")


@dataclass(slots=True)
class _SvgOutputBudget:
    limit: int
    used: int = 0

    def charge(self, text: str) -> None:
        total = self.used + len(text.encode("utf-8"))
        if total > self.limit:
            raise SchPaintLimitError(
                "limit", "output_too_large", detail="SVG output byte limit exceeded"
            )
        self.used = total


class _SvgFragments(list[str]):
    def __init__(self, budget: _SvgOutputBudget) -> None:
        super().__init__()
        self._budget = budget

    def append(self, text: str) -> None:
        self._budget.charge(text)
        super().append(text)


@dataclass(slots=True)
class _RenderState:
    document: SchPaintIR
    options: SchPaintSvgOptions
    output_pixels_per_mil: float
    resource_elements: dict[str, str]
    resource_dimensions: dict[str, tuple[int, int]]
    definitions: list[str]
    body: list[str]
    transforms: list[_Affine]
    transform: _Affine
    clips: list[str]
    group_wrappers: list[int]
    group_roles: list[str]
    text_outliner: SkiaRasterSurface | None
    emitted_source_ids: set[str]
    occupied_source_ids: set[str]
    ordinal_source_ids: dict[int, str]
    stroke_budget: SvgStrokeBudget
    output_limit: int | None = None
    needs_root_join: bool = False
    next_definition: int = 0
    next_clip: int = 0


class SchPaintSvgRenderer:
    """Render validated schematic Paint IR through one portable SVG policy."""

    def __init__(self, options: SchPaintSvgOptions | None = None) -> None:
        if options is not None and not isinstance(options, SchPaintSvgOptions):
            raise TypeError("options must be a SchPaintSvgOptions")
        self.options = options or SchPaintSvgOptions()

    def render(self, document: SchPaintIR) -> str:
        """Return deterministic XML 1.0 SVG for one validated document."""
        return self._render(document)

    def _render(
        self,
        document: SchPaintIR,
        *,
        _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
        _output_limit: int | None = None,
    ) -> str:
        """Return deterministic XML 1.0 SVG for one validated document."""
        if not isinstance(document, SchPaintIR):
            raise TypeError("document must be a SchPaintIR")
        declaration = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            if self.options.include_xml_declaration
            else ""
        )
        scene_limit = (
            None if _output_limit is None else _output_limit - len(declaration)
        )
        if scene_limit is not None and scene_limit < 0:
            raise SchPaintLimitError(
                "limit", "output_too_large", detail="SVG output byte limit exceeded"
            )
        _require_supported_options(self.options)
        viewport = _select_viewport(document, self.options)
        output_width, output_height = _output_size(viewport, self.options)
        state = _new_state(
            document,
            self.options,
            min(
                output_width / (viewport[2] - viewport[0]),
                output_height / (viewport[3] - viewport[1]),
            ),
            output_limit=scene_limit,
        )
        _render_commands(state, _svg_diagnostics=_svg_diagnostics)
        content = _assemble_svg(state, viewport, output_width, output_height)
        return declaration + content


def _new_state(
    document: SchPaintIR,
    options: SchPaintSvgOptions,
    output_pixels_per_mil: float,
    *,
    output_limit: int | None = None,
) -> _RenderState:
    budget = None if output_limit is None else _SvgOutputBudget(output_limit)
    occupied_source_ids = {
        command.source.unique_id
        for command in document.commands
        if command.source is not None and command.source.unique_id
    }
    state = _RenderState(
        document=document,
        options=options,
        output_pixels_per_mil=output_pixels_per_mil,
        resource_elements={},
        resource_dimensions={},
        definitions=[] if budget is None else _SvgFragments(budget),
        body=[] if budget is None else _SvgFragments(budget),
        transforms=[],
        transform=_IDENTITY,
        clips=[],
        group_wrappers=[],
        group_roles=[],
        text_outliner=None,
        emitted_source_ids=set(),
        occupied_source_ids=occupied_source_ids,
        ordinal_source_ids={},
        stroke_budget=SvgStrokeBudget(),
        output_limit=output_limit,
    )
    for resource in document.resources:
        semantic_id = cast(str, resource.id)
        identifier = _next_id(state, "resource")
        state.resource_elements[semantic_id] = identifier
        state.resource_dimensions[semantic_id] = (
            resource.width_px,
            resource.height_px,
        )
        # codec: base64 text is ASCII
        href = "data:image/png;base64," + base64.b64encode(resource.data).decode(
            "ascii"
        )
        state.definitions.append(
            f'<symbol id="{identifier}" viewBox="0 0 {resource.width_px} {resource.height_px}"'
            ' preserveAspectRatio="none">'
            f'<image x="0" y="0" width="{resource.width_px}"'
            f' height="{resource.height_px}" href={_attribute(href)}/></symbol>'
        )
    return state


def _render_commands(
    state: _RenderState,
    *,
    _svg_diagnostics: list[SchPaintDiagnostic] | None = None,
) -> None:
    for command in state.document.commands:
        fields = command.fields
        if command.kind == "begin_group":
            _begin_group(
                state,
                fields,
                command.source,
                command_index=command.index,
                diagnostics=_svg_diagnostics,
            )
        elif command.kind == "end_group":
            _end_group(state)
        elif command.kind == "push_transform":
            _push_transform(state, fields)
        elif command.kind == "pop_transform":
            state.transform = state.transforms.pop()
        elif command.kind == "push_clip":
            _push_clip(state, fields)
        elif command.kind == "pop_clip":
            _pop_clip(state)
        elif not _omit_editor_adornment(state, command.kind, fields, command.source):
            state.stroke_budget.rendering_editor_grid = is_sheet_editor_grid(
                state.document.source_kind,
                state.group_roles,
                command.kind,
                fields,
                command.source,
            )
            try:
                _draw_svg_command(state, command, _svg_diagnostics)
            finally:
                state.stroke_budget.rendering_editor_grid = False


def _omit_editor_adornment(
    state: _RenderState,
    kind: str,
    fields: Mapping[str, object],
    source: SchPaintSourceLink | None,
) -> bool:
    source_kind = state.document.source_kind
    if not state.options.include_editor_grid and is_sheet_editor_grid(
        source_kind, state.group_roles, kind, fields, source
    ):
        return True
    return not state.options.include_editor_hotspots and is_editor_hotspot(
        state.document.source_kind, state.group_roles, kind, fields, source
    )


def _safe_group_attribute(
    state: _RenderState,
    value: str,
    source: SchPaintSourceLink | None,
    *,
    command_index: int | None,
    diagnostics: list[SchPaintDiagnostic] | None,
) -> str:
    if _INVALID_XML_CHARACTER.search(value) is None:
        return value
    if diagnostics is None:
        _validate_xml(value, "")
        return value
    diagnostics.append(
        SchPaintDiagnostic(
            "warning",
            "sanitized_xml_identifier",
            source=source,
            source_kind=state.document.source_kind,  # type: ignore[arg-type]
            command_index=command_index,
        )
    )
    return _INVALID_XML_CHARACTER.sub("\ufffd", value)


def _begin_group(
    state: _RenderState,
    fields: Mapping[str, object],
    source: SchPaintSourceLink | None,
    *,
    command_index: int | None = None,
    diagnostics: list[SchPaintDiagnostic] | None = None,
) -> None:
    should_wrap = (
        state.options.wrap_components
        and source is not None
        and source.record_kind == "component"
        and fields["role"] == "source"
    )
    if should_wrap and source is not None:
        source_key = _safe_group_attribute(
            state,
            source.source_key,
            source,
            command_index=command_index,
            diagnostics=diagnostics,
        )
        state.body.append(f"<g data-sch-component={_attribute(source_key)}>")
    wrapped = int(should_wrap)
    state.group_wrappers.append(wrapped)
    state.group_roles.append(cast(str, fields["role"]))
    role = cast(str, fields["role"])
    fixed_id = {
        "root": "DocumentMainGroup",
        "background": "BackgroundGroup",
        "document_items": "DocumentItemsGroup",
    }.get(role)
    source_id = fixed_id or _source_group_id(state, source)
    identifier = ""
    if source_id:
        source_id = _safe_group_attribute(
            state,
            source_id,
            source,
            command_index=command_index,
            diagnostics=diagnostics,
        )
    if source_id and source_id not in state.emitted_source_ids:
        state.emitted_source_ids.add(source_id)
        identifier = f" id={_attribute(source_id)}"
    if state.options.include_group_metadata:
        state.body.append(
            f"<g{identifier}"
            f" data-sch-occurrence={_attribute(cast(str, fields['occurrence_id']))}"
            f" data-sch-role={_attribute(cast(str, fields['role']))}"
            f" data-sch-paint-pass={_attribute(cast(str, fields['paint_pass']))}>"
        )
    else:
        state.body.append(f"<g{identifier}>")


def _source_group_id(
    state: _RenderState, source: SchPaintSourceLink | None
) -> str | None:
    if source is None:
        return None
    if source.unique_id:
        return source.unique_id
    locator = source.locator
    if (
        state.document.source_kind not in {"schlib_part", "schlib_symbol"}
        or locator["kind"] != "source_ordinal"
    ):
        return None
    ordinal = cast(int, locator["source_ordinal"])
    if ordinal not in state.ordinal_source_ids:
        base = f"AMUID{ordinal:08X}"
        candidate = base
        suffix = 0
        while candidate in state.occupied_source_ids:
            suffix += 1
            candidate = f"{base}_{suffix}"
        state.occupied_source_ids.add(candidate)
        state.ordinal_source_ids[ordinal] = candidate
    return state.ordinal_source_ids[ordinal]


def _end_group(state: _RenderState) -> None:
    state.body.append("</g>")
    state.group_roles.pop()
    if state.group_wrappers.pop():
        state.body.append("</g>")


def _push_transform(state: _RenderState, fields: Mapping[str, object]) -> None:
    values = cast(tuple[float, ...], fields["transform"])
    pushed = cast(_Affine, values)
    state.transforms.append(state.transform)
    state.transform = _compose(pushed, state.transform)


def _push_clip(state: _RenderState, fields: Mapping[str, object]) -> None:
    rect = cast(tuple[float, float, float, float], fields["rect_mil"])
    state.next_clip += 1
    identifier = f"ClipRect{state.next_clip}"
    if state.transform == _IDENTITY:
        left, bottom, right, top = rect
        shape = (
            f'<rect x="{_number(left)}" y="{_number(bottom)}"'
            f' width="{_number(right - left)}" height="{_number(top - bottom)}"/>'
        )
    else:
        points = [_transform(point, state.transform) for point in _rect_corners(rect)]
        path = " ".join(f"{_number(x)},{_number(y)}" for x, y in points)
        shape = f'<polygon points="{path}"/>'
    state.definitions.append(f'<clipPath id="{identifier}">{shape}</clipPath>')
    state.clips.append(identifier)
    state.body.append(f'<g clip-path="url(#{identifier})">')


def _pop_clip(state: _RenderState) -> None:
    state.body.append("</g>")
    state.clips.pop()


def _draw_command(
    state: _RenderState, kind: str, fields: Mapping[str, object], index: int
) -> None:
    element = _draw_element(state, kind, fields, index)
    if element is None:
        return
    if kind in {"draw_polygons", "draw_rounded_rectangle"}:
        paint = cast(Mapping[str, object], fields["paint"])
        state.needs_root_join |= paint["kind"] == "stroke"
    state.body.append(element)


def _draw_element(
    state: _RenderState, kind: str, fields: Mapping[str, object], index: int
) -> str | None:
    fields = _device_stroke_fields(state, kind, fields)
    transform = _matrix_attribute(state.transform)
    if kind == "draw_lines":
        stroke = cast(Mapping[str, object], fields["stroke"])
        raw_points = cast(tuple[tuple[float, float], ...], fields["points_mil"])
        if all(point == raw_points[0] for point in raw_points[1:]):
            return None
        return stroke_lines(raw_points, stroke, transform, state.stroke_budget)
    if kind == "draw_arc":
        return _arc(state, fields, transform)
    if kind == "draw_ellipse":
        return _ellipse(state, fields, transform, index)
    if kind == "draw_polygons":
        return _polygons(state, fields, transform, index)
    if kind == "draw_rounded_rectangle":
        return _rounded_rectangle(state, fields, transform, index)
    if kind == "draw_text":
        return _text(state, fields, transform, index)
    if kind == "draw_image":
        return _image(state, fields, transform)
    raise SchPaintRenderError(
        "render", "unsupported_command", path=f"/commands/{index}", detail=kind
    )


def _device_stroke_fields(
    state: _RenderState, kind: str, fields: Mapping[str, object]
) -> Mapping[str, object]:
    transform = state.transform
    scale = state.output_pixels_per_mil * math.sqrt(
        abs(transform[0] * transform[3] - transform[1] * transform[2])
    )
    if kind in {"draw_lines", "draw_arc"}:
        return {
            **fields,
            "stroke": _device_stroke(
                cast(Mapping[str, object], fields["stroke"]), scale
            ),
        }
    if kind in {"draw_ellipse", "draw_polygons", "draw_rounded_rectangle"}:
        paint = cast(Mapping[str, object], fields["paint"])
        if paint["kind"] == "stroke":
            return {
                **fields,
                "paint": {
                    **paint,
                    "stroke": _device_stroke(
                        cast(Mapping[str, object], paint["stroke"]), scale
                    ),
                },
            }
    return fields


def _device_stroke(stroke: Mapping[str, object], scale: float) -> Mapping[str, object]:
    minimum = cast(float | None, stroke["minimum_device_width_px"])
    if minimum is None or scale <= 0.0:
        return stroke
    width = max(cast(float, stroke["realized_width_mil"]), minimum / scale)
    return {**stroke, "realized_width_mil": width}


def _arc(
    state: _RenderState, fields: Mapping[str, object], transform: str
) -> str | None:
    sweep = cast(float, fields["sweep_degree"])
    stroke = cast(Mapping[str, object], fields["stroke"])
    if sweep == 0.0 or cast(float, stroke["realized_width_mil"]) == 0.0:
        return None
    center = cast(tuple[float, float], fields["center_mil"])
    width = cast(float, fields["width_mil"])
    height = cast(float, fields["height_mil"])
    if abs(sweep) == 360.0:
        return stroke_ellipse(
            center, width, height, stroke, transform, state.stroke_budget
        )
    start = cast(float, fields["start_degree"])
    return stroke_arc(
        center, width, height, start, sweep, stroke, transform, state.stroke_budget
    )


def _ellipse(
    state: _RenderState, fields: Mapping[str, object], transform: str, index: int
) -> str | None:
    paint = cast(Mapping[str, object], fields["paint"])
    if paint["kind"] == "stroke":
        return stroke_ellipse(
            cast(tuple[float, float], fields["center_mil"]),
            cast(float, fields["width_mil"]),
            cast(float, fields["height_mil"]),
            cast(Mapping[str, object], paint["stroke"]),
            transform,
            state.stroke_budget,
        )
    appearance = _paint(state, paint, index)
    if appearance is None:
        return None
    center = cast(tuple[float, float], fields["center_mil"])
    return _ellipse_tag(
        center,
        cast(float, fields["width_mil"]),
        cast(float, fields["height_mil"]),
        appearance,
        transform,
    )


def _ellipse_tag(
    center: _Point, width: float, height: float, appearance: str, transform: str
) -> str:
    radius_x = _derived_radius(width)
    radius_y = _derived_radius(height)
    return (
        f'<ellipse cx="{_number(center[0])}" cy="{_number(center[1])}"'
        f' rx="{_number(radius_x)}" ry="{_number(radius_y)}"'
        f"{appearance}{transform}/>"
    )


def _polygons(
    state: _RenderState, fields: Mapping[str, object], transform: str, index: int
) -> str | None:
    paint = cast(Mapping[str, object], fields["paint"])
    figures = cast(tuple[tuple[tuple[float, float], ...], ...], fields["figures_mil"])
    if paint["kind"] == "stroke":
        return stroke_polygons(
            figures,
            cast(Mapping[str, object], paint["stroke"]),
            transform,
            state.stroke_budget,
        )
    appearance = _paint(state, paint, index)
    if appearance is None:
        return None
    fill_rule = ""
    if paint["kind"] == "fill":
        rule = "evenodd" if paint.get("fill_rule") == "alternate" else "nonzero"
        fill_rule = f' fill-rule="{rule}"'
    if len(figures) == 1:
        return (
            f'<polygon points="{_points(figures[0])}"'
            f"{appearance}{fill_rule}{transform}/>"
        )
    path = " ".join(
        f"M {_point(figure[0])} "
        + " ".join(f"L {_point(point)}" for point in figure[1:])
        + " Z"
        for figure in figures
    )
    return f'<path d="{path}"{appearance}{fill_rule}{transform}/>'


def _rounded_rectangle(
    state: _RenderState, fields: Mapping[str, object], transform: str, index: int
) -> str | None:
    paint = cast(Mapping[str, object], fields["paint"])
    rect = cast(_Rect, fields["rect_mil"])
    if paint["kind"] == "stroke":
        return stroke_rounded_rectangle(
            rect,
            cast(float, fields["radius_x_mil"]),
            cast(float, fields["radius_y_mil"]),
            cast(Mapping[str, object], paint["stroke"]),
            transform,
            state.stroke_budget,
        )
    appearance = _paint(state, paint, index)
    if appearance is None:
        return None
    left, bottom, right, top = rect
    radius_x = cast(float, fields["radius_x_mil"])
    radius_y = cast(float, fields["radius_y_mil"])
    radii = (
        f' rx="{_number(radius_x)}" ry="{_number(radius_y)}"'
        if radius_x > 0.0 and radius_y > 0.0
        else ""
    )
    return (
        f'<rect x="{_number(left)}" y="{_number(bottom)}"'
        f' width="{_number(right - left)}" height="{_number(top - bottom)}"'
        f"{radii}{appearance}{transform}/>"
    )


def _text(
    state: _RenderState, fields: Mapping[str, object], transform: str, index: int
) -> str:
    font = cast(Mapping[str, object], fields["font"])
    if _use_text_paths(state.options, font):
        return _text_paths(state, fields, index)
    text = cast(str, fields["text"])
    _validate_xml(text, f"/commands/{index}/text")
    family_css = _text_family_css(font, index)
    anchor = cast(tuple[float, float], fields["anchor_mil"])
    rotation = cast(float, font["rotation_degree"])
    size = cast(float, font["size_mil"])
    line_space = cast(float, font["line_space_ratio"])
    brush = cast(Mapping[str, object], fields["brush"])
    fill = _brush(state, brush, index)
    lines = re.split(r"\r\n|\r|\n", text)
    visible_lines = [(row, line) for row, line in enumerate(lines) if line]
    advance = size / (1.0 - line_space)
    _require_finite(advance)
    text_anchor, local = _text_frame(anchor, rotation)
    if len(visible_lines) <= 1:
        row, content_line = visible_lines[0] if visible_lines else (0, "")
        placement = (
            f' x="{_number(text_anchor[0])}"'
            f' y="{_number(text_anchor[1] + row * advance)}"'
        )
        content = _text_content(content_line)
    else:
        placement = ""
        content = "".join(
            f'<tspan x="{_number(text_anchor[0])}" y="{_number(text_anchor[1] + row * advance)}">'
            f"{_text_content(line)}</tspan>"
            for row, line in visible_lines
        )
    decoration = _text_decoration(font)
    weight = ' font-weight="700"' if font["bold"] else ""
    style = ' font-style="italic"' if font["italic"] else ""
    return (
        f"<text{placement} font-family={_attribute(family_css)}"
        f' font-size="{_number(size)}"{weight}{style}'
        f"{decoration}{fill}"
        f" transform={_attribute(_combine_svg_transforms(state.transform, local))}"
        f">{content}</text>"
    )


def _use_text_paths(options: SchPaintSvgOptions, font: Mapping[str, object]) -> bool:
    if options.text_mode == "paths":
        return True
    outlined = {name.casefold() for name in options.outline_font_families}
    return any(
        isinstance(name, str) and name.casefold() in outlined
        for name in (font["family"], font["localized_family"])
    )


def _text_family_css(font: Mapping[str, object], index: int) -> str:
    # The face-qualified family (for example "Arial Black") must lead so CSS
    # selects the actual face; the typographic family is only a fallback for
    # environments that cannot resolve the face-qualified name.
    family = cast(str, font["family"])
    _validate_xml(family, f"/commands/{index}/font/family")
    localized = cast(str | None, font["localized_family"])
    if localized:
        _validate_xml(localized, f"/commands/{index}/font/localized_family")
    if localized and localized != family:
        lead = (
            family if _PLAIN_CSS_FAMILY.fullmatch(family) else _css_family_name(family)
        )
        return f"{lead}, {_font_family(localized)}"
    return _font_family(family)


def _text_paths(state: _RenderState, fields: Mapping[str, object], index: int) -> str:
    """Emit one draw_text as viewer-independent glyph outlines."""
    if state.options.text_path_backend == "harfbuzz":
        return _text_paths_harfbuzz(state, fields, index)
    text = cast(str, fields["text"])
    font = cast(Mapping[str, object], fields["font"])
    _validate_xml(text, f"/commands/{index}/text")
    anchor = cast(tuple[float, float], fields["anchor_mil"])
    size = cast(float, font["size_mil"])
    line_space = cast(float, font["line_space_ratio"])
    fill = _brush(state, cast(Mapping[str, object], fields["brush"]), index)
    advance = size / (1.0 - line_space)
    _require_finite(advance)
    text_anchor, local = _text_frame(anchor, cast(float, font["rotation_degree"]))
    data: list[str] = []
    evenodd = False
    for row, line in enumerate(re.split(r"\r\n|\r|\n", text)):
        if not line:
            continue
        outline = _line_outline(state, font, line, index)
        contours, evenodd = outline
        offset_y = text_anchor[1] + row * advance
        for contour in contours:
            data.append(_contour_path(contour, text_anchor[0], offset_y))
    if not data:
        return ""
    rule = ' fill-rule="evenodd"' if evenodd else ""
    return (
        f'<path d="{"".join(data)}"{rule}{fill}'
        f" transform={_attribute(_combine_svg_transforms(state.transform, local))}/>"
    )


def _text_paths_harfbuzz(
    state: _RenderState, fields: Mapping[str, object], index: int
) -> str:
    text = cast(str, fields["text"])
    font = cast(Mapping[str, object], fields["font"])
    _validate_xml(text, f"/commands/{index}/text")
    anchor = cast(_Point, fields["anchor_mil"])
    size = cast(float, font["size_mil"])
    line_space = cast(float, font["line_space_ratio"])
    advance = size / (1.0 - line_space)
    _require_finite(advance)
    text_anchor, local = _text_frame(anchor, cast(float, font["rotation_degree"]))
    family = cast(str, font["family"])
    style = sum(
        bit
        for bit, enabled in (
            (1, font["bold"]),
            (2, font["italic"]),
            (4, font["underline"]),
            (8, font["strikeout"]),
        )
        if enabled
    )
    if state.text_outliner is None:
        state.text_outliner = SkiaRasterSurface(1, 1, text_mode="paths")
    data: list[str] = []
    for row, line in enumerate(re.split(r"\r\n|\r|\n", text)):
        if not line:
            continue
        outlined = state.text_outliner.outline_string(
            line, family, size, style, include_decorations=True
        )
        if outlined is None:
            raise SchPaintRenderError(
                "render", "text_paths_unavailable", path=f"/commands/{index}"
            )
        path, _, _ = outlined
        data.append(
            _skia_svg_path_data(path, text_anchor[0], text_anchor[1] + row * advance)
        )
    if not data:
        return ""
    fill = _brush(state, cast(Mapping[str, object], fields["brush"]), index)
    return (
        f'<path d="{"".join(data)}"{fill}'
        f" transform={_attribute(_combine_svg_transforms(state.transform, local))}/>"
    )


def _skia_svg_path_data(path: skia.Path, offset_x: float, offset_y: float) -> str:
    import skia

    iterator = skia.Path.Iter(path, False)
    parts: list[str] = []
    while True:
        verb, points = iterator.next()
        if verb == skia.Path.kDone_Verb:
            return "".join(parts)
        if verb == skia.Path.kClose_Verb:
            parts.append("Z")
            continue
        if verb == skia.Path.kConic_Verb:
            quadratic = skia.Path.ConvertConicToQuads(
                points[0], points[1], points[2], iterator.conicWeight(), 2
            )
            for position in range(1, len(quadratic), 2):
                parts.append(
                    "Q"
                    + _svg_path_point(quadratic[position], offset_x, offset_y)
                    + " "
                    + _svg_path_point(quadratic[position + 1], offset_x, offset_y)
                )
            continue
        marker, selected = {
            skia.Path.kMove_Verb: ("M", points[-1:]),
            skia.Path.kLine_Verb: ("L", points[-1:]),
            skia.Path.kQuad_Verb: ("Q", points[-2:]),
            skia.Path.kCubic_Verb: ("C", points[-3:]),
        }[verb]
        parts.append(
            marker
            + " ".join(_svg_path_point(point, offset_x, offset_y) for point in selected)
        )


def _svg_path_point(point: skia.Point, offset_x: float, offset_y: float) -> str:
    return f"{_number(point.x() + offset_x)} {_number(point.y() + offset_y)}"


def _line_outline(
    state: _RenderState, font: Mapping[str, object], line: str, index: int
) -> tuple[list[list[tuple[float, float]]], bool]:
    families = [cast(str, font["family"])]
    localized = cast(str | None, font["localized_family"])
    if localized and localized not in families:
        families.append(localized)
    for family in families:
        outline = get_gdiplus_text_outline(
            line,
            family,
            cast(float, font["size_mil"]),
            bold=cast(bool, font["bold"]),
            italic=cast(bool, font["italic"]),
            underline=cast(bool, font["underline"]),
            strikeout=cast(bool, font["strikeout"]),
            flatness=state.options.polygon_text_tolerance_mil,
        )
        if outline is not None:
            return outline
    raise SchPaintRenderError(
        "render", "text_paths_unavailable", path=f"/commands/{index}"
    )


def _contour_path(
    contour: list[tuple[float, float]], offset_x: float, offset_y: float
) -> str:
    parts = [
        f"M{_number(contour[0][0] + offset_x)} {_number(contour[0][1] + offset_y)}"
    ]
    parts.extend(
        f"L{_number(x + offset_x)} {_number(y + offset_y)}" for x, y in contour[1:]
    )
    parts.append("Z")
    return "".join(parts)


def _text_frame(anchor: _Point, rotation: float) -> tuple[_Point, str]:
    x, y = anchor
    cardinal = rotation % 360.0
    if cardinal == 0.0:
        return (x, -y), "scale(1 -1)"
    if cardinal == 90.0:
        return (y, x), "matrix(0 1 1 0 0 0)"
    if cardinal == 180.0:
        return (-x, y), "scale(-1 1)"
    if cardinal == 270.0:
        return (-y, -x), "matrix(0 -1 -1 0 0 0)"
    local = (
        f"translate({_number(x)} {_number(y)}) "
        f"rotate({_number(rotation)}) scale(1 -1) "
        f"translate({_number(-x)} {_number(-y)})"
    )
    return anchor, local


def _image(state: _RenderState, fields: Mapping[str, object], transform: str) -> str:
    resource_id = cast(str, fields["resource_id"])
    resource_element = state.resource_elements[resource_id]
    resource_width, resource_height = state.resource_dimensions[resource_id]
    left, bottom, right, top = cast(_Rect, fields["destination_mil"])
    source_left, source_top, source_right, source_bottom = cast(
        tuple[float, float, float, float], fields["source_pixel"]
    )
    upright = f"translate(0 {_number(bottom + top)}) scale(1 -1)"
    nested = (
        f'<svg x="{_number(left)}" y="{_number(bottom)}"'
        f' width="{_number(right - left)}" height="{_number(top - bottom)}"'
        f' viewBox="{_number(source_left)} {_number(source_top)}'
        f' {_number(source_right - source_left)} {_number(source_bottom - source_top)}"'
        f' preserveAspectRatio="none" overflow="hidden">'
        f'<use href="#{resource_element}"'
        f' width="{resource_width}" height="{resource_height}"'
        f' opacity="{_exact_number(cast(float, fields["opacity"]))}"/>'
        "</svg>"
    )
    return f"<g transform={_attribute(_combine_svg_transforms(state.transform, upright))}>{nested}</g>"


def _paint(state: _RenderState, paint: Mapping[str, object], index: int) -> str | None:
    return _brush(state, cast(Mapping[str, object], paint["brush"]), index)


def _brush(state: _RenderState, brush: Mapping[str, object], index: int) -> str:
    kind = brush["kind"]
    if kind == "solid":
        color, opacity = _color(cast(str, brush["color"]))
        alpha = "" if opacity == "1" else f' fill-opacity="{opacity}"'
        return f' fill="{color}"{alpha}'
    if kind == "linear_gradient":
        identifier = _linear_gradient(state, brush)
        return f' fill="url(#{identifier})"'
    if kind == "pattern":
        identifier = _pattern(state, brush)
        return f' fill="url(#{identifier})"'
    raise SchPaintRenderError(
        "render", "unsupported_brush", path=f"/commands/{index}/brush"
    )


def _linear_gradient(state: _RenderState, brush: Mapping[str, object]) -> str:
    identifier = _next_id(state, "gradient")
    start = cast(tuple[float, float], brush["start_mil"])
    end = cast(tuple[float, float], brush["end_mil"])
    start_color, start_opacity = _color(cast(str, brush["start_color"]))
    end_color, end_opacity = _color(cast(str, brush["end_color"]))
    state.definitions.append(
        f'<linearGradient id="{identifier}" gradientUnits="userSpaceOnUse"'
        f' x1="{_number(start[0])}" y1="{_number(start[1])}"'
        f' x2="{_number(end[0])}" y2="{_number(end[1])}"'
        ' spreadMethod="pad" color-interpolation="sRGB">'
        f'<stop offset="0" stop-color="{start_color}" stop-opacity="{start_opacity}"/>'
        f'<stop offset="1" stop-color="{end_color}" stop-opacity="{end_opacity}"/>'
        "</linearGradient>"
    )
    return identifier


def _pattern(state: _RenderState, brush: Mapping[str, object]) -> str:
    identifier = _next_id(state, "pattern")
    to_x, to_y = cast(tuple[float, float], brush["source_to_mil"])
    size_x, size_y = cast(tuple[float, float], brush["source_size_mil"])
    slope = cast(float, brush["source_slope_degree"])
    resource_element = state.resource_elements[cast(str, brush["source_resource_id"])]
    pattern_transform = f"rotate({_number(slope)} {_number(to_x)} {_number(to_y)})"
    state.definitions.append(
        f'<pattern id="{identifier}" patternUnits="userSpaceOnUse"'
        f' x="{_number(to_x)}" y="{_number(to_y)}"'
        f' width="{_number(size_x)}" height="{_number(size_y)}"'
        f" patternTransform={_attribute(pattern_transform)}>"
        f'<use href="#{resource_element}" x="{_number(to_x)}" y="{_number(to_y)}"'
        f' width="{_number(size_x)}" height="{_number(size_y)}"'
        f' opacity="{_exact_number(cast(float, brush["opacity"]))}"/>'
        "</pattern>"
    )
    return identifier


def _assemble_svg(
    state: _RenderState, viewport: _Rect, width: float, height: float
) -> str:
    left, bottom, right, top = viewport
    logical_width, logical_height = right - left, top - bottom
    attributes = (
        ' xmlns="http://www.w3.org/2000/svg"'
        f' width="{_number(width)}" height="{_number(height)}"'
    )
    if state.options.include_view_box:
        attributes += (
            f' viewBox="0 0 {_number(logical_width)} {_number(logical_height)}"'
        )
        root_transform = f"matrix(1 0 0 -1 {_number(-left)} {_number(top)})"
    else:
        scale = min(width / logical_width, height / logical_height)
        dx = (width - scale * logical_width) / 2.0
        dy = (height - scale * logical_height) / 2.0
        root_transform = (
            f"matrix({_number(scale)} 0 0 {_number(-scale)} "
            f"{_number(dx - scale * left)} {_number(dy + scale * top)})"
        )
    definitions = ["<defs>", *state.definitions, "</defs>"] if state.definitions else []
    background = _background(state.options.background, viewport)
    join = ' stroke-linejoin="round"' if state.needs_root_join else ""
    scene = (
        '<g id="scene" xml:space="preserve" dominant-baseline="text-before-edge"'
        ' style="white-space:pre" fill="none"'
        f' stroke-linecap="round"{join}'
        f" transform={_attribute(root_transform)}>"
    )
    parts = [
        f"<svg{attributes}>",
        *definitions,
        scene,
        background,
        *state.body,
        "</g></svg>",
    ]
    if state.output_limit is not None:
        budget = _SvgOutputBudget(state.output_limit)
        for part in parts:
            budget.charge(part)
    return "".join(parts)


def _background(color: str | None, viewport: _Rect) -> str:
    if color is None:
        return ""
    left, bottom, right, top = viewport
    rgb, opacity = _color(color)
    return (
        f'<rect x="{_number(left)}" y="{_number(bottom)}"'
        f' width="{_number(right - left)}" height="{_number(top - bottom)}"'
        f' fill="{rgb}" fill-opacity="{opacity}"/>'
    )


def _select_viewport(document: SchPaintIR, options: SchPaintSvgOptions) -> _Rect:
    selected = options.viewport_mil or document.viewport_mil
    if selected is None:
        raise SchPaintRenderError("render", "missing_viewport")
    padding = options.padding_mil
    viewport = (
        selected[0] - padding,
        selected[1] - padding,
        selected[2] + padding,
        selected[3] + padding,
    )
    for value in viewport:
        _require_finite(value)
    if viewport[0] >= viewport[2] or viewport[1] >= viewport[3]:
        raise SchPaintRenderError("render", "invalid_derived_viewport")
    return viewport


def _output_size(viewport: _Rect, options: SchPaintSvgOptions) -> tuple[float, float]:
    logical_width = viewport[2] - viewport[0]
    logical_height = viewport[3] - viewport[1]
    if options.width_px is None and options.height_px is None:
        result = (
            logical_width * _CSS_PIXELS_PER_MIL,
            logical_height * _CSS_PIXELS_PER_MIL,
        )
        return _finite_size(result)
    if options.width_px is None:
        height = cast(float, options.height_px)
        return _finite_size((height * logical_width / logical_height, height))
    if options.height_px is None:
        width = options.width_px
        return _finite_size((width, width * logical_height / logical_width))
    return _finite_size((options.width_px, options.height_px))


def _require_supported_options(options: SchPaintSvgOptions) -> None:
    if options.embed_bundled_fallback_fonts:
        raise SchPaintRenderError("render", "unsupported_bundled_fallback_fonts")


def _validate_positive(value: float | None, name: str) -> None:
    if value is not None and (not _is_number(value) or value <= 0.0):
        raise ValueError(f"{name} must be finite and positive")


def _validate_nonnegative(value: float, name: str) -> None:
    if not _is_number(value) or value < 0.0:
        raise ValueError(f"{name} must be finite and nonnegative")


def _validate_viewport(value: object) -> _Rect:
    if not isinstance(value, tuple) or len(value) != 4:
        raise ValueError("viewport_mil must be a four-value tuple")
    if not all(_is_number(item) for item in value):
        raise ValueError("viewport_mil values must be finite numbers")
    result = cast(_Rect, tuple(float(item) for item in value))
    if result[0] >= result[2] or result[1] >= result[3]:
        raise ValueError("viewport_mil must be canonical and nondegenerate")
    return result


def _normalize_background(value: str) -> str:
    if not isinstance(value, str) or _BACKGROUND.fullmatch(value) is None:
        raise ValueError("background must be #rrggbb or #rrggbbaa")
    normalized = value.lower()
    return normalized + "ff" if len(normalized) == 7 else normalized


def _is_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _number(value: float) -> str:
    _require_finite(value)
    if value == 0.0:
        return "0"
    if (
        type(value) is int
        and abs(value) < 1_000_000_000.0
        or type(value) is float
        and abs(value) < 1_000_000_000.0
        and value.is_integer()
    ):
        return str(int(value))
    if abs(value) >= 1.0:
        nearest_half = round(value * 2.0) / 2.0
        if abs(value - nearest_half) <= 0.001:
            value = nearest_half
    if 0.00005 <= abs(value) < 1_000_000_000.0:
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return _exact_number(value)


def _exact_number(value: float) -> str:
    _require_finite(value)
    # codec: RFC 8785 number text is ASCII
    return rfc8785.dumps(float(value)).decode("ascii")


def _require_finite(value: float) -> None:
    if not math.isfinite(value):
        raise SchPaintRenderError("render", "nonfinite_derived_value")


def _finite_size(value: tuple[float, float]) -> tuple[float, float]:
    _require_finite(value[0])
    _require_finite(value[1])
    return value




def _color(value: str) -> tuple[str, str]:
    return value[:7], _exact_number(int(value[7:9], 16) / 255.0)


def _points(values: tuple[_Point, ...]) -> str:
    return " ".join(_point(value) for value in values)


def _point(value: _Point) -> str:
    return f"{_number(value[0])},{_number(value[1])}"


def _ellipse_point(center: _Point, width: float, height: float, angle: float) -> _Point:
    radians = math.radians(angle)
    return (
        center[0] + width / 2.0 * math.cos(radians),
        center[1] + height / 2.0 * math.sin(radians),
    )


def _matrix_attribute(transform: _Affine) -> str:
    if transform == _IDENTITY:
        return ""
    return f" transform={_attribute(_matrix(transform))}"


def _matrix(transform: _Affine) -> str:
    return "matrix(" + " ".join(_number(value) for value in transform) + ")"


def _combine_svg_transforms(transform: _Affine, local: str) -> str:
    prefix = "" if transform == _IDENTITY else _matrix(transform) + " "
    return prefix + local


def _compose(pushed: _Affine, current: _Affine) -> _Affine:
    p11, p12, p21, p22, pdx, pdy = pushed
    c11, c12, c21, c22, cdx, cdy = current
    result = (
        p11 * c11 + p12 * c21,
        p11 * c12 + p12 * c22,
        p21 * c11 + p22 * c21,
        p21 * c12 + p22 * c22,
        pdx * c11 + pdy * c21 + cdx,
        pdx * c12 + pdy * c22 + cdy,
    )
    for value in result:
        _require_finite(value)
    return result


def _transform(point: _Point, affine: _Affine) -> _Point:
    x, y = point
    m11, m12, m21, m22, dx, dy = affine
    result = x * m11 + y * m21 + dx, x * m12 + y * m22 + dy
    _require_finite(result[0])
    _require_finite(result[1])
    return result


def _rect_corners(rect: _Rect) -> tuple[_Point, ...]:
    left, bottom, right, top = rect
    return (left, bottom), (right, bottom), (right, top), (left, top)


def _next_id(state: _RenderState, kind: str) -> str:
    identifier = f"paint-{kind}-{state.next_definition}"
    state.next_definition += 1
    return identifier


def _text_decoration(font: Mapping[str, object]) -> str:
    decorations = []
    if font["underline"]:
        decorations.append("underline")
    if font["strikeout"]:
        decorations.append("line-through")
    return "" if not decorations else f' text-decoration="{" ".join(decorations)}"'


def _css_family_name(value: str) -> str:
    safe = []
    for character in value:
        if character.isascii() and (character.isalnum() or character in " -_"):
            safe.append(character)
        else:
            safe.append(f"\\{ord(character):06x} ")
    return f'"{"".join(safe)}"'


def _css_family(value: str) -> str:
    return f"{_css_family_name(value)}, sans-serif"


def _font_family(value: str) -> str:
    if _PLAIN_CSS_FAMILY.fullmatch(value):
        return value
    return _css_family(value)


def _validate_xml(value: str, path: str) -> None:
    if _INVALID_XML_CHARACTER.search(value) is not None:
        raise SchPaintRenderError("render", "unrepresentable_xml_character", path=path)


def _attribute(value: str) -> str:
    _validate_xml(value, "")
    escaped = (
        value.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    return f'"{escaped}"'


def _text_content(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


__all__ = ("SchPaintSvgOptions", "SchPaintSvgRenderer")


def _mark_svg_incomplete(svg: str, count: int) -> str:
    """Mark only generated partial previews; leave full output byte-exact."""
    if count == 0:
        return svg
    start = svg.index("<svg ")
    end = svg.index(">", start) + 1
    text = (
        f"Incomplete rendering; {count} diagnostics were reported. See source warnings."
    )
    return svg[:end] + "\n  <desc>" + escape(text) + "</desc>" + svg[end:]


def _draw_svg_command(
    state: _RenderState,
    command: SchPaintCommand,
    diagnostics: list[SchPaintDiagnostic] | None,
) -> None:
    try:
        _draw_command(state, command.kind, command.fields, command.index)
    except SchPaintRenderError as error:
        if diagnostics is None:
            raise
        # Portable command identity is not presented as a reader admission UID.
        link = command.source
        logging.getLogger(__name__).warning(
            "Incomplete schematic SVG: command_index=%s portable_source_key=%r "
            "portable_uid=%r code=%s reason=%s path=%r detail=%r",
            command.index,
            None if link is None else link.source_key,
            None if link is None else link.unique_id,
            error.code,
            error.reason,
            error.path,
            error.detail,
        )
        # The SVG writer left this drawing command out.
        diagnostics.append(
            SchPaintDiagnostic(
                "error",
                error.reason,
                error.detail,
                source=link,
                source_kind=state.document.source_kind,
                command_index=command.index,
            )
        )
