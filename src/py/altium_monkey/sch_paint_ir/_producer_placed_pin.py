"""Ordinary scalar pin bodies in their saved document coordinate frame."""

from __future__ import annotations

from dataclasses import dataclass

from altium_monkey._sch_managed_numeric import managed_internal_coord, unchecked_i32
from altium_monkey._sch_source_admission import _SourceAdmission
from altium_monkey.altium_record_sch__component import AltiumSchComponent
from altium_monkey.altium_record_sch__implementation import (
    AltiumSchImplementation,
    AltiumSchImplementationList,
    AltiumSchMapDefiner,
    AltiumSchMapDefinerList,
)
from altium_monkey.altium_record_sch__parameter import AltiumSchParameter
from altium_monkey.altium_record_sch__pin import AltiumSchPin
from altium_monkey.altium_record_types import LineStyle, LineWidth
from altium_monkey.altium_sch_enums import IeeeSymbol, PinElectrical, Rotation90
from altium_monkey._sch_paint_source_context import _PaintSourceContext

from ._errors import SchPaintRenderError
from ._producer import SceneBuilder
from ._producer_hotspots import emit_hotspots
from ._producer_label import LabelPainter
from ._producer_pin import solid_brush
from ._producer_pin_symbols import PinSymbols, resolve_symbols
from ._producer_placed_pin_text import (
    emit_placed_pin_text,
    require_visible_pin_context,
)
from ._producer_shape_native import _stroke
from ._producer_sheet import _native_point_storage, _project
from ._producer_wires import native_stroke
from ._producer_connections import EditorConnections
from ._producer_wires import (
    EffectiveJunctionColors,
    EffectiveJunctionSettings,
    emit_junction_points,
)
from ._view import SchPaintView

type NativePoint = tuple[int, int]


@dataclass(frozen=True, slots=True)
class PreparedPlacedPin:
    """Detached native body facts with the actual admitted pin identity."""

    source: AltiumSchPin
    body: NativePoint
    end: NativePoint
    color: int
    requires_context: bool = False
    warnings: tuple[str, ...] = ()


def prepare_placed_pin(
    pin: AltiumSchPin, owner: AltiumSchComponent, admission: _SourceAdmission
) -> PreparedPlacedPin:
    """Admit an ordinary scalar pin and nonpainting hidden metadata."""
    if type(pin) is not AltiumSchPin or admission.parent(pin) is not owner:
        raise SchPaintRenderError("render", "unsupported_direct_placed_pin")
    _require_plain_pin(pin, owner)
    _require_nonpainting_children(pin, admission)
    requires_context = _requires_painter_context(pin)
    warnings: tuple[str, ...] = ()
    if requires_context:
        warnings = _require_display_source(pin, owner, admission)
    body, end = _placed_pin_points(pin)
    return PreparedPlacedPin(
        pin, body, end, int(pin.color or 0), requires_context, warnings
    )


def placed_pin_end(pin: AltiumSchPin) -> NativePoint:
    """Return the native electrical tip without admitting a painted pin body."""
    return _placed_pin_points(pin)[1]


def _placed_pin_points(pin: AltiumSchPin) -> tuple[NativePoint, NativePoint]:
    body = (
        managed_internal_coord(pin.location.x, pin.location.x_frac),
        managed_internal_coord(pin.location.y, pin.location.y_frac),
    )
    # Altium's pin end location adds its own orientation/length with Int32
    # arithmetic. The saved document point already includes owner placement.
    length = managed_internal_coord(pin.length, pin.pin_length_frac or 0)
    dx, dy = {
        Rotation90.DEG_0: (length, 0),
        Rotation90.DEG_90: (0, length),
        Rotation90.DEG_180: (-length, 0),
        Rotation90.DEG_270: (0, -length),
    }[pin.orientation]
    end = unchecked_i32(body[0] + dx), unchecked_i32(body[1] + dy)
    return body, end


def emit_placed_pin(
    builder: SceneBuilder,
    pin: PreparedPlacedPin,
    *,
    view: SchPaintView,
    area_color: int,
    labels: LabelPainter | None = None,
    context: _PaintSourceContext | None = None,
    surface_color: int | None = None,
    connections: EditorConnections | None = None,
    junction_settings: EffectiveJunctionSettings | None = None,
    junction_colors: EffectiveJunctionColors | None = None,
    effective_color: int | None = None,
) -> None:
    """Emit the native body followed by the requested ordinary tip markers."""
    if connections is not None and junction_settings is None:
        raise SchPaintRenderError("render", "missing_junction_settings_context")
    if pin.requires_context:
        symbols = _emit_visible_pin(
            builder,
            pin,
            labels,
            context,
            surface_color,
            effective_color=effective_color,
        )
        if view.hotspots:
            emit_hotspots(builder, (pin.end,), area_color=area_color)
        _emit_pin_junctions(
            builder, pin, connections, junction_settings, junction_colors
        )
        symbols.emit_inner(builder)
        return
    builder.check_polyline_points(2)
    builder.line(
        _project(_native_point_storage(*pin.body)),
        _project(_native_point_storage(*pin.end)),
        _stroke(
            LineWidth.SMALL,
            pin.color if effective_color is None else effective_color,
            LineStyle.SOLID,
            "round",
        ),
    )
    if view.hotspots:
        emit_hotspots(builder, (pin.end,), area_color=area_color)
    _emit_pin_junctions(builder, pin, connections, junction_settings, junction_colors)


def _emit_pin_junctions(
    builder: SceneBuilder,
    pin: PreparedPlacedPin,
    connections: EditorConnections | None,
    settings: EffectiveJunctionSettings | None,
    colors: EffectiveJunctionColors | None,
) -> None:
    if connections is not None:
        emit_junction_points(
            builder,
            (pin.end,),
            connections,
            junction_settings=settings,
            junction_colors=colors,
        )


def _require_plain_pin(pin: AltiumSchPin, owner: AltiumSchComponent) -> None:
    # A component with ShowHiddenPins draws its hidden pins; the child filter
    # (Altium's current-part primitive filter) has already left the others out.
    if pin.is_hidden and not owner.show_hidden_pins:
        raise SchPaintRenderError("render", "unsupported_direct_placed_pin_display")
    # Altium's bus-pin test checks the designator's brackets, without a range parser.
    if "[" in pin.designator and "]" in pin.designator:
        raise SchPaintRenderError("render", "unsupported_direct_placed_bus_pin")
    if pin.orientation not in (
        Rotation90.DEG_0,
        Rotation90.DEG_90,
        Rotation90.DEG_180,
        Rotation90.DEG_270,
    ):
        raise SchPaintRenderError("render", "unsupported_direct_placed_pin_orientation")
    if pin.electrical not in tuple(PinElectrical) or any(
        symbol not in tuple(IeeeSymbol)
        for symbol in (
            pin.symbol_inner,
            pin.symbol_outer,
            pin.symbol_inner_edge,
            pin.symbol_outer_edge,
        )
    ):
        raise SchPaintRenderError("render", "unsupported_direct_placed_pin_symbols")


def _requires_painter_context(pin: AltiumSchPin) -> bool:
    return (
        pin.show_name
        or pin.show_designator
        or pin.electrical != PinElectrical.PASSIVE
        or any(
            symbol != IeeeSymbol.NONE
            for symbol in (
                pin.symbol_inner,
                pin.symbol_outer,
                pin.symbol_inner_edge,
                pin.symbol_outer_edge,
            )
        )
    )


def _require_nonpainting_children(
    pin: AltiumSchPin, admission: _SourceAdmission
) -> None:
    for child in admission.children(pin, ()):
        # Altium's pin save creates hidden PinUniqueId parameters; its virtual
        # parameter drawing paints only the nonhidden virtual branches.
        if type(child) is not AltiumSchParameter:
            raise SchPaintRenderError(
                "render", "unsupported_direct_placed_pin_children"
            )
        assert isinstance(child, AltiumSchParameter)
        if not child.is_hidden or child.is_image_parameter:
            raise SchPaintRenderError(
                "render", "unsupported_direct_placed_pin_children"
            )


def _require_display_source(
    pin: AltiumSchPin, owner: AltiumSchComponent, admission: _SourceAdmission
) -> tuple[str, ...]:
    if pin.orientation not in tuple(Rotation90) or owner.orientation not in tuple(
        Rotation90
    ):
        raise SchPaintRenderError("render", "unsupported_direct_visible_pin_placement")
    if pin.symbol_line_width not in (0, 1, 2, 3):
        raise SchPaintRenderError("render", "unsupported_direct_visible_pin_width")
    warnings: list[str] = []
    if any(
        (
            pin.selected_functions,
            pin.hide_name_as_function,
            pin.symbolic_name,
            pin.show_symbolic_name_as_function,
        )
    ):
        warnings.append("pin_function_unrendered")
    if pin.show_designator or owner.show_hidden_pins:
        if _has_unrendered_pad_designator(pin, owner, admission):
            warnings.append("pin_pad_map_unrendered")
    return tuple(warnings)


def _has_unrendered_pad_designator(
    pin: AltiumSchPin, owner: AltiumSchComponent, admission: _SourceAdmission
) -> bool:
    # Altium's pin drawing draws the pin's pad designator:
    # the map definer of the pin designator in the component's first current
    # PCBLIB implementation (Altium's current implementation by model type), else
    # the designator itself. Maps of other model types, such as SIM, never
    # apply. A pad designator that differs from the designator is drawn using
    # the stored designator with a warning instead of dropping the pin.
    definer = _current_footprint_map_definer(pin.designator, owner, admission)
    return definer is not None and definer.implementation_designators != [
        pin.designator
    ]


def _current_footprint_map_definer(
    designator: str, owner: AltiumSchComponent, admission: _SourceAdmission
) -> AltiumSchMapDefiner | None:
    for implementation in _component_implementations(owner, admission):
        if implementation.is_current and implementation.model_type.upper() == "PCBLIB":
            return _map_definer(designator, implementation, admission)
    return None


def _component_implementations(
    owner: AltiumSchComponent, admission: _SourceAdmission
) -> list[AltiumSchImplementation]:
    # Altium's owner update makes the implementations of an ImplementationList direct
    # children of the component, in stored order (Altium's implementation list).
    found: list[AltiumSchImplementation] = []
    for child in admission.children(owner, owner.children):
        if isinstance(child, AltiumSchImplementationList):
            found.extend(
                item
                for item in admission.children(child, child.children)
                if isinstance(item, AltiumSchImplementation)
            )
        elif isinstance(child, AltiumSchImplementation):
            found.append(child)
    return found


def _map_definer(
    designator: str,
    implementation: AltiumSchImplementation,
    admission: _SourceAdmission,
) -> AltiumSchMapDefiner | None:
    # Altium's map-definer lookup: an ordinal case-insensitive
    # dictionary in which the first definer of an interface designator wins.
    key = designator.upper()
    for child in admission.children(implementation, implementation.children):
        if not isinstance(child, AltiumSchMapDefinerList):
            continue
        for definer in admission.children(child, child.children):
            if (
                isinstance(definer, AltiumSchMapDefiner)
                and definer.designator_interface.upper() == key
            ):
                return definer
    return None


def _emit_visible_pin(
    builder: SceneBuilder,
    pin: PreparedPlacedPin,
    labels: LabelPainter | None,
    context: _PaintSourceContext | None,
    surface_color: int | None,
    *,
    effective_color: int | None = None,
) -> PinSymbols:
    if labels is None or context is None or surface_color is None:
        raise SchPaintRenderError("render", "unsupported_direct_visible_pin_context")
    require_visible_pin_context(pin.source, context, labels)
    stem = native_stroke(
        100_000, pin.color if effective_color is None else effective_color
    )
    pen = native_stroke(
        (0, 100_000, 300_000, 500_000)[int(pin.source.symbol_line_width)],
        pin.color if effective_color is None else effective_color,
    )
    brush = solid_brush(surface_color)
    symbols = resolve_symbols(pin.source, context, pen, brush)
    symbols.check_parent_output(builder, stem)
    builder.line(
        _project(_native_point_storage(*pin.body)),
        _project(_native_point_storage(*pin.end)),
        stem,
    )
    symbols.emit_outer(builder)
    emit_placed_pin_text(
        builder,
        pin.source,
        context,
        labels,
        inner_bounds=symbols.inner_bounds,
        effective_default_color=effective_color,
    )
    return symbols
