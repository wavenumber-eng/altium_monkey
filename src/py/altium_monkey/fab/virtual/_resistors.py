"""Virtual resistor symbol layers (``RESISTORS_TOP``, ``RESISTORS_BOTTOM``).

Resolution precedence per fitted component on the requested side:
1. Per-component config override (``resistors.overrides.<ref>``)
2. Footprint / component parameters (``RESISTOR_STYLE``, ``RESISTOR_COLOR``)
3. Auto-detection heuristics (designator prefix ``R`` or resistor keywords
   with cross-family prefix guard).

Supports both IEEE 6-peak ``"zigzag"`` (default) and IEC ``"box"`` styles,
scaled from pad center to pad center so leads terminate on each terminal's
pad center.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from msgspec import UNSET

from altium_monkey.fab.geometry.placed import PlacedItem, PlacedLayer

from ._diodes import (
    _component_text_blob,
    _darken_hex,
    _has_word_token,
    _parse_color,
    _split_pins_by_name,
)
from ._params import EffectiveComponentParams, VirtualDiagnosticCollector
from ._passives import (
    collect_side_lands_and_holes,
    compute_inter_pad_frame,
    polyline_strokes,
)
from ._types import (
    VIRTUAL_LAYER_SPECS,
    ResistorStyle,
    VirtualItemStyle,
    VirtualLayerOptions,
    VirtualLayerResult,
)
from ._visibility import (
    designator_prefix,
    is_component_fitted_for_assembly,
    is_other_component_family_prefix,
    lookup_designator_override,
    resolve_component_visibility,
)

if TYPE_CHECKING:
    from altium_monkey.fab.view.queries import FabView
    from altium_monkey.fab_view_contracts.generated import (
        FabComponent,
        FabComponentPin,
    )

_SUPPRESS_VALUES = frozenset({"none", "false", "off", "no", "0", "disable", "disabled"})
_DEFAULT_COLOR = "#059669"
_DEFAULT_STROKE = "#047857"
_MIN_LINE_WIDTH_NM = 35_000.0
_MAX_LINE_WIDTH_NM = 180_000.0

# Exact 6-peak IEEE zig-zag normalized to u in [-0.5, +0.5], v in [-0.12, +0.12].
_ZIGZAG_POINTS: tuple[tuple[float, float], ...] = (
    (-0.50, 0.00),
    (-0.30, 0.00),
    (-0.25, -0.12),
    (-0.15, 0.12),
    (-0.05, -0.12),
    (0.05, 0.12),
    (0.15, -0.12),
    (0.25, 0.12),
    (0.30, 0.00),
    (0.50, 0.00),
)


@dataclass(frozen=True, slots=True)
class ResolvedResistor:
    """Resolved resistor classification, style, and terminal pin grouping."""

    component: FabComponent
    ref: str
    pin_a: tuple[FabComponentPin, ...]
    pin_b: tuple[FabComponentPin, ...]
    style: ResistorStyle
    fill_color: str
    stroke_color: str


def _normalize_resistor_style(raw: str | None) -> ResistorStyle | None:
    if raw is None:
        return None
    tok = raw.strip().lower()
    if not tok:
        return None
    if tok in {"zigzag", "zig-zag", "zig_zag", "ieee", "ansi"}:
        return "zigzag"
    if tok in {"box", "iec", "rect", "rectangle"}:
        return "box"
    return None


def _is_resistor_family(
    component: FabComponent,
    blob_lower: str,
    options: VirtualLayerOptions,
    *,
    has_explicit_declaration: bool,
) -> bool:
    if has_explicit_declaration:
        return True
    cfg = options.resistors
    prefix = designator_prefix(component)
    own_prefixes = frozenset(
        p.strip().upper() for p in cfg.designator_prefixes if p.strip()
    )
    if prefix and prefix in own_prefixes:
        return True
    other_prefixes = (
        *options.diodes.designator_prefixes,
        *options.capacitors.designator_prefixes,
        *options.inductors.designator_prefixes,
    )
    if is_other_component_family_prefix(
        prefix, own_prefixes=own_prefixes, other_prefixes=other_prefixes
    ):
        return False
    return any(_has_word_token(blob_lower, kw) for kw in cfg.keywords)


def resolve_resistor_component(
    component: FabComponent,
    options: VirtualLayerOptions,
    *,
    view: FabView | None = None,
    collector: VirtualDiagnosticCollector | None = None,
) -> ResolvedResistor | None:
    """Resolve whether ``component`` is a 2-terminal resistor and its symbol style."""
    if not component.fitted:
        return None
    pins = component.pins
    if isinstance(pins, type(UNSET)) or len(pins) < 2:
        return None

    cfg = options.resistors
    override = lookup_designator_override(cfg.overrides, component)
    has_semantic_override = override is not None and (
        override.style is not None or override.color is not None
    )

    ref = (
        component.output_designator
        if isinstance(component.output_designator, str) and component.output_designator
        else component.designator
    ).strip()
    effective = EffectiveComponentParams(
        view, component, options.parameter_source, collector
    )
    blob_lower = _component_text_blob(component, effective).lower()

    style_param = effective.raw_value(cfg.style_parameter)
    if (
        not has_semantic_override
        and style_param is not None
        and style_param.strip().lower() in _SUPPRESS_VALUES
    ):
        return None

    parsed_style = _normalize_resistor_style(style_param)
    if not _is_resistor_family(
        component,
        blob_lower,
        options,
        has_explicit_declaration=(has_semantic_override or parsed_style is not None),
    ):
        return None

    unique_names = sorted({p.name.strip() for p in pins if p.name.strip()})
    if len(unique_names) != 2:
        return None
    pin_a, _ = _split_pins_by_name(pins, unique_names[0])
    pin_b, _ = _split_pins_by_name(pins, unique_names[1])
    if not pin_a or not pin_b:
        return None

    style: ResistorStyle = (
        override.style
        if override is not None and override.style is not None
        else (parsed_style if parsed_style is not None else cfg.style)
    )

    color_param = effective.raw_value(cfg.color_parameter)
    explicit_color = _parse_color(override.color if override else None) or _parse_color(
        color_param
    )
    if explicit_color is not None:
        fill_color = explicit_color
        stroke_color = _darken_hex(explicit_color)
    else:
        fill_color = _DEFAULT_COLOR
        stroke_color = _DEFAULT_STROKE

    return ResolvedResistor(
        component=component,
        ref=ref,
        pin_a=pin_a,
        pin_b=pin_b,
        style=style,
        fill_color=fill_color,
        stroke_color=stroke_color,
    )


def build_resistors_layer(
    view: FabView,
    side: Literal["top", "bottom"],
    options: VirtualLayerOptions,
) -> VirtualLayerResult:
    """Build ``RESISTORS_TOP`` or ``RESISTORS_BOTTOM``."""
    key = "RESISTORS_TOP" if side == "top" else "RESISTORS_BOTTOM"
    spec = VIRTUAL_LAYER_SPECS[key]
    layer = PlacedLayer(spec.name, spec.role, spec.side)
    cfg = options.resistors

    lands_by_owner, lands_by_pin, hole_centers = collect_side_lands_and_holes(
        view, side
    )

    items: list[PlacedItem] = []
    styles: dict[str, VirtualItemStyle] = {}
    owners: dict[str, str] = {}
    collector = VirtualDiagnosticCollector()

    for comp in view.placements():
        if comp.side != side or not is_component_fitted_for_assembly(
            comp, view, options.visibility
        ):
            continue
        resolved = resolve_resistor_component(
            comp, options, view=view, collector=collector
        )
        if resolved is None:
            continue
        ov = lookup_designator_override(cfg.overrides, comp)
        if not resolve_component_visibility(
            comp,
            "resistors",
            options.visibility,
            override=(ov.enabled if ov is not None else None),
            visibility_mode=cfg.visibility_mode,
            view=view,
            parameter_source=options.parameter_source,
            collector=collector,
        ):
            continue
        start_len = len(items)

        frame = compute_inter_pad_frame(
            resolved.pin_a,
            resolved.pin_b,
            comp_id=comp.id,
            side=side,
            lands_by_owner=lands_by_owner,
            lands_by_pin=lands_by_pin,
            hole_centers=hole_centers,
        )
        if frame is None:
            continue

        su = frame.full_len
        sv = min(frame.full_len, frame.span * 2.0)
        line_w = min(
            max(min(su * 0.055, frame.span * 0.08), _MIN_LINE_WIDTH_NM),
            _MAX_LINE_WIDTH_NM,
        )
        stroke_style = VirtualItemStyle(
            stroke=resolved.stroke_color,
            halo_color="#FFFFFF",
            halo_width_nm=line_w * 2.0,
        )
        prefix_id = f"res.{comp.id}"

        if resolved.style == "box":
            # IEC rectangle u in [-0.3, +0.3], v in [-0.14, +0.14] + leads
            for lead_idx, (u0, u1) in enumerate(((-0.5, -0.3), (0.3, 0.5))):
                for st in polyline_strokes(
                    [frame.point(u0 * su, 0.0), frame.point(u1 * su, 0.0)],
                    width_nm=line_w,
                    layer_name=spec.name,
                    layer_key=spec.key,
                    kind="resistor_lead",
                    id_prefix=f"{prefix_id}.lead{lead_idx}",
                ):
                    items.append(st)
                    styles[st.id] = stroke_style
            box_pts = [
                frame.point(-0.30 * su, -0.14 * sv),
                frame.point(0.30 * su, -0.14 * sv),
                frame.point(0.30 * su, 0.14 * sv),
                frame.point(-0.30 * su, 0.14 * sv),
                frame.point(-0.30 * su, -0.14 * sv),
            ]
            for st in polyline_strokes(
                box_pts,
                width_nm=line_w,
                layer_name=spec.name,
                layer_key=spec.key,
                kind="resistor_body",
                id_prefix=f"{prefix_id}.box",
            ):
                items.append(st)
                styles[st.id] = stroke_style
        else:
            # IEEE 6-peak zig-zag
            lead_left = [
                frame.point(_ZIGZAG_POINTS[0][0] * su, 0.0),
                frame.point(_ZIGZAG_POINTS[1][0] * su, 0.0),
            ]
            lead_right = [
                frame.point(_ZIGZAG_POINTS[-2][0] * su, 0.0),
                frame.point(_ZIGZAG_POINTS[-1][0] * su, 0.0),
            ]
            for lead_idx, pts in enumerate((lead_left, lead_right)):
                for st in polyline_strokes(
                    pts,
                    width_nm=line_w,
                    layer_name=spec.name,
                    layer_key=spec.key,
                    kind="resistor_lead",
                    id_prefix=f"{prefix_id}.lead{lead_idx}",
                ):
                    items.append(st)
                    styles[st.id] = stroke_style
            zig_pts = [
                frame.point(u_n * su, v_n * sv) for u_n, v_n in _ZIGZAG_POINTS[1:-1]
            ]
            for st in polyline_strokes(
                zig_pts,
                width_nm=line_w,
                layer_name=spec.name,
                layer_key=spec.key,
                kind="resistor_body",
                id_prefix=f"{prefix_id}.zig",
            ):
                items.append(st)
                styles[st.id] = stroke_style

        for new_item in items[start_len:]:
            owners[new_item.id] = comp.id

    return VirtualLayerResult(
        key=spec.key,
        layer=layer,
        placed=tuple(items),
        styles=styles,
        color_mode=cfg.color_mode,
        owners=owners,
        diagnostics=collector.to_tuple(),
    )
