"""Virtual inductor symbol/polarity layers (``INDUCTORS_TOP``, ``INDUCTORS_BOTTOM``).

Resolution precedence per fitted component on the requested side:
1. Per-component config override (``inductors.overrides.<ref>``)
2. Footprint / component parameters (``INDUCTOR_POLARITY_PAD``, ``PIN1_PAD``
   fallback on inductor-classified parts, ``INDUCTOR_TYPE``, ``INDUCTOR_COLOR``)
3. Auto-detection heuristics (designator prefixes ``L``, ``FB``, ``IND`` or
   inductor keywords with cross-family prefix guard).

By default (``include_non_polarized=False``), only inductors with a declared
polarity/start pad are rendered; enabling ``include_non_polarized=True`` draws
all detected 2-terminal inductors.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from msgspec import UNSET

from altium_monkey.fab.geometry.placed import (
    COINCIDENT_NM,
    PlacedArea,
    PlacedDisk,
    PlacedItem,
    PlacedLayer,
    PlacedStroke,
)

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
_POLARIZED_TYPE_TOKENS = frozenset(
    {"polarized", "polarised", "pol", "coupled", "dot", "start"}
)
_NON_POLARIZED_TYPE_TOKENS = frozenset(
    {
        "non_polarized",
        "non-polarized",
        "nonpolarized",
        "unpolarized",
        "standard",
        "normal",
    }
)

_DEFAULT_COLOR = "#7C3AED"
_DEFAULT_STROKE = "#5B21B6"
_MIN_LINE_WIDTH_NM = 35_000.0
_MAX_LINE_WIDTH_NM = 180_000.0


@dataclass(frozen=True, slots=True)
class ResolvedInductor:
    """Resolved inductor classification and terminal pin grouping."""

    component: FabComponent
    ref: str
    polarity_pins: tuple[FabComponentPin, ...]
    other_pins: tuple[FabComponentPin, ...]
    polarized: bool
    fill_color: str
    stroke_color: str


from functools import partial
from ._passives import parse_polarized_type_token

_parse_inductor_type_polarized = partial(
    parse_polarized_type_token,
    polarized_tokens=_POLARIZED_TYPE_TOKENS,
    non_polarized_tokens=_NON_POLARIZED_TYPE_TOKENS,
)


def _is_inductor_family(
    component: FabComponent,
    blob_lower: str,
    options: VirtualLayerOptions,
    *,
    has_explicit_declaration: bool,
) -> bool:
    if has_explicit_declaration:
        return True
    cfg = options.inductors
    prefix = designator_prefix(component)
    own_prefixes = frozenset(
        p.strip().upper() for p in cfg.designator_prefixes if p.strip()
    )
    if prefix and prefix in own_prefixes:
        return True
    other_prefixes = (
        *options.diodes.designator_prefixes,
        *options.capacitors.designator_prefixes,
        *options.resistors.designator_prefixes,
    )
    if is_other_component_family_prefix(
        prefix, own_prefixes=own_prefixes, other_prefixes=other_prefixes
    ):
        return False
    return any(_has_word_token(blob_lower, kw) for kw in cfg.keywords)


def _resolve_polarity_pad(
    override_pad: str | None,
    polarity_param: str | None,
    pin1_param: str | None,
) -> tuple[str | None, bool]:
    """Return ``(pad_spec, explicitly_suppressed)`` from override -> polarity param -> pin1 fallback."""
    for candidate in (override_pad, polarity_param, pin1_param):
        if candidate is None:
            continue
        cleaned = candidate.strip()
        if not cleaned:
            continue
        if cleaned.lower() in _SUPPRESS_VALUES:
            return None, True
        return cleaned, False
    return None, False


def resolve_inductor_component(
    component: FabComponent,
    options: VirtualLayerOptions,
    *,
    view: FabView | None = None,
    collector: VirtualDiagnosticCollector | None = None,
) -> ResolvedInductor | None:
    """Resolve whether ``component`` is an inductor and determine its polarity pad."""
    if not component.fitted:
        return None
    pins = component.pins
    if isinstance(pins, type(UNSET)) or len(pins) < 2:
        return None

    cfg = options.inductors
    override = lookup_designator_override(cfg.overrides, component)
    has_semantic_override = override is not None and (
        override.polarity_pad is not None
        or override.polarized is not None
        or override.color is not None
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

    type_param = effective.raw_value(cfg.type_parameter)
    if (
        not has_semantic_override
        and type_param is not None
        and type_param.strip().lower() in _SUPPRESS_VALUES
    ):
        return None

    polarity_param = effective.raw_value(cfg.polarity_parameter)
    type_polarized = _parse_inductor_type_polarized(type_param)

    if not _is_inductor_family(
        component,
        blob_lower,
        options,
        has_explicit_declaration=(
            has_semantic_override
            or type_polarized is not None
            or polarity_param is not None
        ),
    ):
        return None

    pin1_param = effective.raw_value(cfg.pin1_fallback_parameter)
    pad_spec, suppressed = _resolve_polarity_pad(
        override.polarity_pad if override is not None else None,
        polarity_param,
        pin1_param,
    )

    if override is not None and override.polarized is not None:
        polarized = override.polarized
    elif type_polarized is not None:
        polarized = type_polarized
    elif suppressed:
        polarized = False
    else:
        polarized = pad_spec is not None

    unique_names = sorted({p.name.strip() for p in pins if p.name.strip()})
    if pad_spec is not None:
        pol_pins, other_pins = _split_pins_by_name(pins, pad_spec)
        if not pol_pins or not other_pins:
            return None
    elif len(unique_names) == 2:
        pol_pins, _ = _split_pins_by_name(pins, unique_names[0])
        other_pins, _ = _split_pins_by_name(pins, unique_names[1])
    else:
        return None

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

    return ResolvedInductor(
        component=component,
        ref=ref,
        polarity_pins=pol_pins,
        other_pins=other_pins,
        polarized=polarized,
        fill_color=fill_color,
        stroke_color=stroke_color,
    )


def _inductor_bulge_normal(
    u: tuple[float, float],
    side: Literal["top", "bottom"],
) -> tuple[float, float]:
    """Return the canonical unit normal direction in which inductor coil humps bulge.

    Drafting rule (invariant under swapping terminal A <-> B):
    - Horizontal or near-horizontal (``|ux| >= |uy|``, including 0 / 180 / +/-45 deg):
      humps always bulge upward (``+Y``).
    - Vertical or near-vertical (``|uy| > |ux|``, including 90 / 270 deg):
      humps always bulge right (``+X`` on top; ``-X`` on bottom so mirrored
      bottom-view drawings still face right).
    """
    ux, uy = u
    n1 = (-uy, ux)
    n2 = (uy, -ux)
    if abs(ux) + 1e-9 >= abs(uy):
        return n1 if n1[1] >= n2[1] else n2
    if side == "bottom":
        return n1 if n1[0] <= n2[0] else n2
    return n1 if n1[0] >= n2[0] else n2


def build_inductors_layer(
    view: FabView,
    side: Literal["top", "bottom"],
    options: VirtualLayerOptions,
) -> VirtualLayerResult:
    """Build ``INDUCTORS_TOP`` or ``INDUCTORS_BOTTOM``."""
    key = "INDUCTORS_TOP" if side == "top" else "INDUCTORS_BOTTOM"
    spec = VIRTUAL_LAYER_SPECS[key]
    layer = PlacedLayer(spec.name, spec.role, spec.side)
    cfg = options.inductors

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
        resolved = resolve_inductor_component(
            comp, options, view=view, collector=collector
        )
        if resolved is None:
            continue
        ov = lookup_designator_override(cfg.overrides, comp)
        if not resolve_component_visibility(
            comp,
            "inductors",
            options.visibility,
            override=(ov.enabled if ov is not None else None),
            visibility_mode=cfg.effective_visibility_mode,
            is_polarized=resolved.polarized,
            view=view,
            parameter_source=options.parameter_source,
            collector=collector,
        ):
            continue
        start_len = len(items)

        frame = compute_inter_pad_frame(
            resolved.polarity_pins,
            resolved.other_pins,
            comp_id=comp.id,
            side=side,
            lands_by_owner=lands_by_owner,
            lands_by_pin=lands_by_pin,
            hole_centers=hole_centers,
        )
        if frame is None:
            continue

        half_u = 0.5 * frame.full_len
        coil_span = min(frame.full_len * 0.68, frame.span * 2.2)
        hump_r = coil_span / 8.0
        if hump_r <= COINCIDENT_NM:
            continue
        half_coil = 0.5 * coil_span
        line_w = min(max(hump_r * 0.34, _MIN_LINE_WIDTH_NM), _MAX_LINE_WIDTH_NM)
        stroke_style = VirtualItemStyle(
            stroke=resolved.stroke_color,
            halo_color="#FFFFFF",
            halo_width_nm=line_w * 2.0,
        )
        prefix_id = f"ind.{comp.id}"

        # Leads terminate at each terminal's pad center (+/-0.5 * full_len)
        for lead_idx, (u0, u1) in enumerate(
            ((-half_u, -half_coil), (half_coil, half_u))
        ):
            for st in polyline_strokes(
                [frame.point(u0, 0.0), frame.point(u1, 0.0)],
                width_nm=line_w,
                layer_name=spec.name,
                layer_key=spec.key,
                kind="inductor_lead",
                id_prefix=f"{prefix_id}.lead{lead_idx}",
            ):
                items.append(st)
                styles[st.id] = stroke_style

        # 4 contiguous 180-degree semicircular coil humps (centers at -3/8, -1/8, +1/8, +3/8).
        # Orient humps consistently regardless of 0/180 or 90/270 pad ordering:
        # upward (+Y) when horizontal/near-horizontal, rightward (+X, or -X on bottom)
        # when vertical/near-vertical.
        bulge_n = _inductor_bulge_normal(frame.u, side)
        n_ccw = (-frame.u[1], frame.u[0])
        arc_cw = (bulge_n[0] * n_ccw[0] + bulge_n[1] * n_ccw[1]) > 0.0
        for idx, mult in enumerate((-3.0, -1.0, 1.0, 3.0)):
            cu = mult * hump_r
            arc_start = frame.point(cu - hump_r, 0.0)
            arc_end = frame.point(cu + hump_r, 0.0)
            arc_center = frame.point(cu, 0.0)
            arc_id = f"{prefix_id}.coil{idx}"
            items.append(
                PlacedStroke(
                    layer=spec.name,
                    net=None,
                    kind="inductor_coil",
                    id=arc_id,
                    source=None,
                    start=arc_start,
                    end=arc_end,
                    center=arc_center,
                    clockwise=arc_cw,
                    width=line_w,
                    cap="round",
                    layer_key=spec.key,
                )
            )
            styles[arc_id] = stroke_style

        # Filled polarity dot above the polarity pin (on the hump/bulge side)
        if resolved.polarized:
            dot_r = max(min(hump_r * 0.52, 220_000.0), 55_000.0)
            bulge_vs_p = (
                1.0
                if (bulge_n[0] * frame.p[0] + bulge_n[1] * frame.p[1]) >= 0.0
                else -1.0
            )
            dot_u = max(-half_coil - hump_r * 0.65, -half_u + dot_r * 0.3)
            dot_center = frame.point(dot_u, bulge_vs_p * hump_r * 1.05)
            dot_id = f"{prefix_id}.dot"
            items.append(
                PlacedArea(
                    layer=spec.name,
                    net=None,
                    kind="inductor_polarity_dot",
                    id=dot_id,
                    source=None,
                    shape=PlacedDisk(dot_center, dot_r),
                    layer_key=spec.key,
                )
            )
            styles[dot_id] = VirtualItemStyle(
                fill=resolved.fill_color,
                stroke=resolved.stroke_color,
                halo_color="#FFFFFF",
                halo_width_nm=line_w * 1.8,
            )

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
