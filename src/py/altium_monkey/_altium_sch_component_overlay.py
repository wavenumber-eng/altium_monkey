"""Bounded component overlay drawing calls in signed internal units."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Literal, TYPE_CHECKING

from ._altium_record_sch__harness_layout import (
    _harness_drawing_color,
    _unchecked_i32,
)
from .altium_sch_paint_order import _ManagedPaintRectangle

if TYPE_CHECKING:
    from .altium_record_sch__component import AltiumSchComponent
    from ._sch_paint_source_context import _PaintSourceContext


_HATCH_STEP = 500_000


@dataclass(frozen=True, slots=True)
class _ComponentOverlayDrawCall:
    kind: Literal["line", "rectangle"]
    coordinates: tuple[int, int, int, int]
    pen: Literal["missing", "cross", "gray_box"]


def _overlay_line(
    x1: int, y1: int, x2: int, y2: int, pen: Literal["missing", "cross", "gray_box"]
) -> _ComponentOverlayDrawCall:
    return _ComponentOverlayDrawCall(
        "line",
        (
            _unchecked_i32(x1),
            _unchecked_i32(y1),
            _unchecked_i32(x2),
            _unchecked_i32(y2),
        ),
        pen,
    )


def _hatch_45(
    edges: tuple[int, int, int, int], pen: Literal["missing", "cross", "gray_box"]
) -> Iterator[_ComponentOverlayDrawCall]:
    left, top, right, bottom = edges
    x, y = _unchecked_i32(left + _HATCH_STEP), _unchecked_i32(top + _HATCH_STEP)
    while x < right and y < bottom:
        yield _overlay_line(x, top, left, y, pen)
        x, y = _unchecked_i32(x + _HATCH_STEP), _unchecked_i32(y + _HATCH_STEP)
    residual = _unchecked_i32(y - bottom)
    while x < right:
        yield _overlay_line(x, top, left + residual, bottom, pen)
        x, residual = (
            _unchecked_i32(x + _HATCH_STEP),
            _unchecked_i32(residual + _HATCH_STEP),
        )
    residual = _unchecked_i32(x - right)
    while y < bottom:
        yield _overlay_line(left, y, right, top + residual, pen)
        residual, y = (
            _unchecked_i32(residual + _HATCH_STEP),
            _unchecked_i32(y + _HATCH_STEP),
        )
    dx, dy = _unchecked_i32(x - right), _unchecked_i32(y - bottom)
    x, y = _unchecked_i32(x - _HATCH_STEP), _unchecked_i32(y - _HATCH_STEP)
    while x > left and y > top:
        yield _overlay_line(x - dx, bottom, right, y - dy, pen)
        x, y = _unchecked_i32(x - _HATCH_STEP), _unchecked_i32(y - _HATCH_STEP)


def _hatch_135(
    edges: tuple[int, int, int, int], pen: Literal["missing", "cross", "gray_box"]
) -> Iterator[_ComponentOverlayDrawCall]:
    left, top, right, bottom = edges
    x, y = _unchecked_i32(left + _HATCH_STEP), _unchecked_i32(bottom - _HATCH_STEP)
    while x < right and y > top:
        yield _overlay_line(x, bottom, left, y, pen)
        x, y = _unchecked_i32(x + _HATCH_STEP), _unchecked_i32(y - _HATCH_STEP)
    residual = _unchecked_i32(top - y)
    while x < right:
        yield _overlay_line(left + residual, top, x, bottom, pen)
        x, residual = (
            _unchecked_i32(x + _HATCH_STEP),
            _unchecked_i32(residual + _HATCH_STEP),
        )
    residual = _unchecked_i32(x - right)
    while y > top:
        yield _overlay_line(right, bottom - residual, left, y, pen)
        residual, y = (
            _unchecked_i32(residual + _HATCH_STEP),
            _unchecked_i32(y - _HATCH_STEP),
        )
    dx, dy = _unchecked_i32(x - right), _unchecked_i32(y - top)
    x, y = _unchecked_i32(x - _HATCH_STEP), _unchecked_i32(y + _HATCH_STEP)
    while x > left and y < bottom:
        yield _overlay_line(x - dx, top, right, y - dy, pen)
        x, y = _unchecked_i32(x - _HATCH_STEP), _unchecked_i32(y + _HATCH_STEP)


def _overlay_calls(
    edges: tuple[int, int, int, int],
    missing: bool,
    graphics: Literal["cross", "gray_box"] | None,
) -> Iterator[_ComponentOverlayDrawCall]:
    if missing:
        yield from _hatch_45(edges, "missing")
    if graphics is None:
        return
    left, top, right, bottom = edges
    if graphics == "cross":
        yield _overlay_line(left, top, right, bottom, "cross")
        yield _overlay_line(left, bottom, right, top, "cross")
        return
    yield _ComponentOverlayDrawCall("rectangle", edges, "gray_box")
    yield from _hatch_45(edges, "gray_box")
    yield from _hatch_135(edges, "gray_box")


def _component_overlay_draw_calls(
    bounds: _ManagedPaintRectangle,
    *,
    missing: bool = False,
    graphics: Literal["cross", "gray_box"] | None = None,
    max_calls: int = 100_000,
) -> tuple[_ComponentOverlayDrawCall, ...]:
    """Prepare ordered raw calls; callers still own pens, transforms and emission."""
    if type(max_calls) is not int or max_calls < 0:
        raise ValueError("component overlay call limit must be a nonnegative integer")
    if graphics not in (None, "cross", "gray_box"):
        raise ValueError("unknown component overlay graphics")
    if any(
        type(value) is not int or value != _unchecked_i32(value)
        for value in (bounds.x, bounds.y, bounds.width, bounds.height)
    ):
        raise ValueError("component overlay rectangle must contain signed int32 values")
    edges = (
        bounds.x,
        bounds.y,
        _unchecked_i32(bounds.x + bounds.width),
        _unchecked_i32(bounds.y + bounds.height),
    )
    calls: list[_ComponentOverlayDrawCall] = []
    # Every managed loop iteration yields once. A shared cap bounds even wrapped
    # lattice cycles and both overlay phases; no partial calls escape on failure.
    for call in _overlay_calls(edges, missing, graphics):
        if len(calls) >= max_calls:
            raise ValueError("component overlay call limit exceeded")
        calls.append(call)
    return tuple(calls)


@dataclass(frozen=True, slots=True)
class _ComponentOverlayColors:
    """Already-resolved object/painter colors, not inferred editor settings."""

    missing: int
    cross: int
    gray_box: int


@dataclass(frozen=True, slots=True)
class _ComponentDrawingColorState:
    """Captured draw-object flags, not inferred from persisted properties."""

    owner_document_present: bool
    _draw_disabled: bool
    _draw_dimmed: bool
    _draw_compilation_masked: bool
    _draw_editable_in_current_view: bool


def _component_drawing_color(
    ctx: _PaintSourceContext, state: _ComponentDrawingColorState, color: int
) -> int:
    if not state.owner_document_present:
        return color
    return _harness_drawing_color(state, color, ctx)


def _component_overlay_palette(
    ctx: _PaintSourceContext, state: _ComponentDrawingColorState
) -> tuple[_ComponentOverlayColors, int]:
    from ._sch_paint_source_context import modify_color

    # Altium's sheet area colour, ARGB -459521, becomes Win32 BGR 0xFFFCF8.
    background = ctx.sheet_area_color if state.owner_document_present else 0xFFFCF8
    masked = modify_color(50, 0x808080, background)
    gray = _component_drawing_color(ctx, state, 0xA9A9A9)
    cross = _component_drawing_color(ctx, state, 0x0000FF)
    return _ComponentOverlayColors(gray, cross, gray), _component_drawing_color(
        ctx, state, masked
    )


@dataclass(frozen=True, slots=True)
class _ComponentOverlayText:
    """Prepared text, transformed font/brush and unzoomed internal-unit metrics.

    Font registration, measurement backend and object/monochrome color policy
    are resolved by the caller, not inferred from persisted component records.
    """

    text: str
    font: Mapping[str, object]
    brush: Mapping[str, object]
    measure: Callable[[str], tuple[float, float]]


@dataclass(frozen=True, slots=True)
class _ComponentOverlayCapture:
    """One component's prepared overlay branch, not an alternate-symbol loader."""

    source: AltiumSchComponent
    missing: bool
    variant_option_present: bool
    graphics: Literal["cross", "gray_box"] | None
    use_text: bool
    bounds: _ManagedPaintRectangle | None
    colors: _ComponentOverlayColors
    text: _ComponentOverlayText | None = None
    max_operations: int = 100_000
    max_text_characters: int = 1_000_000
    primitive_color: int | None = None


def _component_override_color(color: int | None) -> int:
    if type(color) is not int or not 0 <= color <= 0xFFFFFFFF:
        raise ValueError("component override color must be a uint32 integer")
    return color & 0xFFFFFF


def _component_primitive_context(
    ctx: _PaintSourceContext,
    source: AltiumSchComponent,
    overlay: _ComponentOverlayCapture | None,
) -> _PaintSourceContext:
    if source.override_colors:
        return ctx.with_color_overrides(
            area_color=_component_override_color(source.area_color),
            line_color=_component_override_color(source.color),
            pin_color=_component_override_color(source.pin_color),
        )
    if overlay is None or not overlay.variant_option_present:
        return ctx.with_color_overrides()
    color = overlay.primitive_color
    if color is None:
        raise NotImplementedError("variant primitives require a prepared masked color")
    if type(color) is not int or not 0 <= color <= 0xFFFFFF:
        raise ValueError("variant primitive color must be a 24-bit Win32 BGR integer")
    return ctx.with_color_overrides(area_color=color, line_color=color, pin_color=color)


def _component_paint_contexts(
    ctx: _PaintSourceContext, source: AltiumSchComponent
) -> tuple[_PaintSourceContext, _PaintSourceContext]:
    overlay = ctx._component_overlay_capture
    if overlay is None and ctx._component_variant_capture is None:
        return ctx, ctx
    if overlay is not None and overlay.source is not source:
        raise ValueError("component overlay capture has a different source")
    # The component resets overrides before overlays and the outer junction
    # pass. Neither those phases nor nested components inherit its captures.
    outer = ctx.with_color_overrides()
    outer._component_overlay_capture = None
    outer._component_variant_capture = None
    return _component_primitive_context(outer, source, overlay), outer


def _validate_overlay_emission(
    text: _ComponentOverlayText | None, max_operations: int, max_text_characters: int
) -> bool:
    if any(
        type(value) is not int or value < 0
        for value in (max_operations, max_text_characters)
    ):
        raise ValueError("component overlay limits must be nonnegative integers")
    if text is None or not text.text:
        return False
    if len(text.text) > max_text_characters // 2:
        raise ValueError("component overlay text character limit exceeded")
    if max_operations == 0:
        raise ValueError("component overlay call limit exceeded")
    return True
