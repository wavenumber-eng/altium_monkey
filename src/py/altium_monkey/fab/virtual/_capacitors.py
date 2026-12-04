"""Virtual capacitor orientation/symbol layers (``CAPACITORS_TOP``, ``CAPACITORS_BOTTOM``).

Resolution precedence per fitted component on the requested side:
1. Per-component config override (``capacitors.overrides.<ref>``)
2. Footprint / component parameters (``CAPACITOR_TYPE``, ``POSITIVE_PAD``,
   ``NEGATIVE_PAD``, ``CAPACITOR_COLOR``)
3. Auto-detection heuristics (designator prefix ``C`` or capacitor keywords
   with cross-family prefix guard), distinguishing polarized capacitors
   (tantalum, electrolytic, polymer, supercap, ``+``/``-`` pad tokens, or
   explicit polarity parameters) from non-polarized MLCC/ceramic/film parts.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from msgspec import UNSET

from altium_monkey.fab.geometry.placed import (
    COINCIDENT_NM,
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
_POS_PAD_TOKENS = frozenset({"+", "POS", "POSITIVE", "A", "ANODE"})
_NEG_PAD_TOKENS = frozenset({"-", "NEG", "NEGATIVE", "K", "CATHODE"})

_POLARIZED_TYPE_TOKENS = frozenset(
    {
        "polarized",
        "polarised",
        "pol",
        "tantalum",
        "tant",
        "electrolytic",
        "elec",
        "polymer",
        "supercap",
        "niobium",
    }
)
_NON_POLARIZED_TYPE_TOKENS = frozenset(
    {
        "non_polarized",
        "non-polarized",
        "nonpolarized",
        "np",
        "bipolar",
        "mlcc",
        "ceramic",
        "film",
        "mica",
        "standard",
        "normal",
    }
)
_MLCC_GUARD_TOKENS = (
    "mlcc",
    "ceramic",
    "cer",
    "c0g",
    "np0",
    "x5r",
    "x7r",
    "x7s",
    "x6s",
    "y5v",
    "film",
    "mica",
    "non-polarized",
    "nonpolarized",
    "bipolar",
)
_POLARIZED_KEYWORDS = (
    "tantalum",
    "tant",
    "electrolytic",
    "elec",
    "alum",
    "aluminum",
    "aluminium",
    "polymer",
    "supercap",
    "polarized",
    "polarised",
    "niobium",
    "cpol",
    "cap_pol",
    "c_tant",
    "c_alu",
    "eia-3216",
    "eia-3528",
    "eia-6032",
    "eia-7343",
    "eia3216",
    "eia3528",
    "eia6032",
    "eia7343",
    "case_a",
    "case_b",
    "case_c",
    "case_d",
    "case_e",
    "case-a",
    "case-b",
    "case-c",
    "case-d",
    "case-e",
)

_DEFAULT_COLOR = "#0D9488"
_DEFAULT_STROKE = "#0F766E"
_MIN_LINE_WIDTH_NM = 35_000.0
_MAX_LINE_WIDTH_NM = 180_000.0
_ARC_HALF_ANGLE_RAD = math.radians(29.0)


@dataclass(frozen=True, slots=True)
class ResolvedCapacitor:
    """Resolved capacitor classification and terminal pin grouping."""

    component: FabComponent
    ref: str
    positive_pins: tuple[FabComponentPin, ...]
    negative_pins: tuple[FabComponentPin, ...]
    polarized: bool
    fill_color: str
    stroke_color: str


from functools import partial
from ._passives import parse_polarized_type_token

_parse_cap_type_polarized = partial(
    parse_polarized_type_token,
    polarized_tokens=_POLARIZED_TYPE_TOKENS,
    non_polarized_tokens=_NON_POLARIZED_TYPE_TOKENS,
)


def _is_capacitor_family(
    component: FabComponent,
    blob_lower: str,
    options: VirtualLayerOptions,
    *,
    has_override: bool,
    has_type_param: bool,
) -> bool:
    if has_override or has_type_param:
        return True
    cfg = options.capacitors
    prefix = designator_prefix(component)
    own_prefixes = frozenset(
        p.strip().upper() for p in cfg.designator_prefixes if p.strip()
    )
    if prefix and prefix in own_prefixes:
        return True
    other_prefixes = (
        *options.diodes.designator_prefixes,
        *options.inductors.designator_prefixes,
        *options.resistors.designator_prefixes,
    )
    if is_other_component_family_prefix(
        prefix, own_prefixes=own_prefixes, other_prefixes=other_prefixes
    ):
        return False
    return any(_has_word_token(blob_lower, kw) for kw in cfg.keywords)


def _infer_capacitor_polarized(
    pins: tuple[FabComponentPin, ...],
    blob_lower: str,
    *,
    override_polarized: bool | None,
    type_polarized: bool | None,
    has_explicit_polarity_pad: bool,
) -> bool:
    if override_polarized is not None:
        return override_polarized
    if type_polarized is not None:
        return type_polarized
    if has_explicit_polarity_pad:
        return True
    has_pos_tok = any(p.name.strip().upper() in _POS_PAD_TOKENS for p in pins)
    has_neg_tok = any(p.name.strip().upper() in _NEG_PAD_TOKENS for p in pins)
    if has_pos_tok and has_neg_tok:
        return True
    if any(_has_word_token(blob_lower, kw) for kw in _MLCC_GUARD_TOKENS):
        return False
    return any(_has_word_token(blob_lower, kw) for kw in _POLARIZED_KEYWORDS)


def _assign_capacitor_pins(
    pins: tuple[FabComponentPin, ...],
    *,
    pos_spec: str | None,
    neg_spec: str | None,
    polarized: bool,
    default_positive_pad: str,
) -> tuple[tuple[FabComponentPin, ...], tuple[FabComponentPin, ...]]:
    unique_names = sorted({p.name.strip() for p in pins if p.name.strip()})
    if pos_spec is not None and neg_spec is not None:
        pos_pins, _ = _split_pins_by_name(pins, pos_spec)
        neg_pins, _ = _split_pins_by_name(pins, neg_spec)
        return pos_pins, neg_pins
    if len(unique_names) != 2:
        return (), ()
    if pos_spec is not None:
        return _split_pins_by_name(pins, pos_spec)
    if neg_spec is not None:
        neg_pins, pos_pins = _split_pins_by_name(pins, neg_spec)
        return pos_pins, neg_pins
    if polarized:
        tok_pos = tuple(p for p in pins if p.name.strip().upper() in _POS_PAD_TOKENS)
        tok_neg = tuple(p for p in pins if p.name.strip().upper() in _NEG_PAD_TOKENS)
        if tok_pos and tok_neg:
            return tok_pos, tok_neg
        pos_pins, neg_pins = _split_pins_by_name(pins, default_positive_pad)
        if pos_pins and neg_pins:
            return pos_pins, neg_pins
    first, _ = _split_pins_by_name(pins, unique_names[0])
    second, _ = _split_pins_by_name(pins, unique_names[1])
    return first, second


def resolve_capacitor_component(
    component: FabComponent,
    options: VirtualLayerOptions,
    *,
    view: FabView | None = None,
    collector: VirtualDiagnosticCollector | None = None,
) -> ResolvedCapacitor | None:
    """Resolve whether ``component`` is a capacitor and determine its polarity and pins."""
    if not component.fitted:
        return None
    pins = component.pins
    if isinstance(pins, type(UNSET)) or len(pins) < 2:
        return None

    cfg = options.capacitors
    override = lookup_designator_override(cfg.overrides, component)
    has_semantic_override = override is not None and (
        override.positive_pad is not None
        or override.negative_pad is not None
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

    type_polarized = _parse_cap_type_polarized(type_param)
    if not _is_capacitor_family(
        component,
        blob_lower,
        options,
        has_override=has_semantic_override,
        has_type_param=(type_polarized is not None),
    ):
        return None

    pos_raw = (
        override.positive_pad
        if override is not None and override.positive_pad is not None
        else effective.raw_value(cfg.positive_parameter)
    )
    neg_raw = (
        override.negative_pad
        if override is not None and override.negative_pad is not None
        else effective.raw_value(cfg.negative_parameter)
    )
    pos_spec = (
        pos_raw
        if pos_raw is not None and pos_raw.strip().lower() not in _SUPPRESS_VALUES
        else None
    )
    neg_spec = (
        neg_raw
        if neg_raw is not None and neg_raw.strip().lower() not in _SUPPRESS_VALUES
        else None
    )

    polarized = _infer_capacitor_polarized(
        pins,
        blob_lower,
        override_polarized=(override.polarized if override is not None else None),
        type_polarized=type_polarized,
        has_explicit_polarity_pad=(pos_spec is not None or neg_spec is not None),
    )

    pos_pins, neg_pins = _assign_capacitor_pins(
        pins,
        pos_spec=pos_spec,
        neg_spec=neg_spec,
        polarized=polarized,
        default_positive_pad=cfg.default_positive_pad,
    )
    if not pos_pins or not neg_pins:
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

    return ResolvedCapacitor(
        component=component,
        ref=ref,
        positive_pins=pos_pins,
        negative_pins=neg_pins,
        polarized=polarized,
        fill_color=fill_color,
        stroke_color=stroke_color,
    )


def build_capacitors_layer(
    view: FabView,
    side: Literal["top", "bottom"],
    options: VirtualLayerOptions,
) -> VirtualLayerResult:
    """Build ``CAPACITORS_TOP`` or ``CAPACITORS_BOTTOM``."""
    key = "CAPACITORS_TOP" if side == "top" else "CAPACITORS_BOTTOM"
    spec = VIRTUAL_LAYER_SPECS[key]
    layer = PlacedLayer(spec.name, spec.role, spec.side)
    cfg = options.capacitors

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
        resolved = resolve_capacitor_component(
            comp, options, view=view, collector=collector
        )
        if resolved is None:
            continue
        ov = lookup_designator_override(cfg.overrides, comp)
        if not resolve_component_visibility(
            comp,
            "capacitors",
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
            resolved.positive_pins,
            resolved.negative_pins,
            comp_id=comp.id,
            side=side,
            lands_by_owner=lands_by_owner,
            lands_by_pin=lands_by_pin,
            hole_centers=hole_centers,
        )
        if frame is None:
            continue

        half_u = 0.5 * frame.full_len
        plate_scale = min(frame.full_len * 0.65, frame.span / 1.5)
        line_w = min(max(plate_scale * 0.10, _MIN_LINE_WIDTH_NM), _MAX_LINE_WIDTH_NM)
        stroke_style = VirtualItemStyle(
            stroke=resolved.stroke_color,
            halo_color="#FFFFFF",
            halo_width_nm=line_w * 2.0,
        )
        prefix_id = f"cap.{comp.id}"

        # Leads terminate at each terminal's pad center (+/-0.5 * full_len).
        plate_u = min(0.18 * plate_scale, half_u * 0.40)
        for lead_idx, (u0, u1) in enumerate(((-half_u, -plate_u), (plate_u, half_u))):
            for st in polyline_strokes(
                [frame.point(u0, 0.0), frame.point(u1, 0.0)],
                width_nm=line_w,
                layer_name=spec.name,
                layer_key=spec.key,
                kind="capacitor_lead",
                id_prefix=f"{prefix_id}.lead{lead_idx}",
            ):
                items.append(st)
                styles[st.id] = stroke_style

        if resolved.polarized:
            # Flat anode plate at u = -plate_u, v in [-0.75, +0.75] * plate_scale
            anode_h = 0.75 * plate_scale
            for st in polyline_strokes(
                [frame.point(-plate_u, -anode_h), frame.point(-plate_u, anode_h)],
                width_nm=line_w * 1.15,
                layer_name=spec.name,
                layer_key=spec.key,
                kind="capacitor_plate",
                id_prefix=f"{prefix_id}.anode",
            ):
                items.append(st)
                styles[st.id] = stroke_style

            # Curved cathode arc centered at u = plate_u + 1.6*scale, r = 1.6*scale, sweeping +/-29 deg
            arc_r = 1.6 * plate_scale
            arc_center_u = plate_u + arc_r
            arc_end_u = arc_center_u - arc_r * math.cos(_ARC_HALF_ANGLE_RAD)
            arc_end_v = arc_r * math.sin(_ARC_HALF_ANGLE_RAD)
            arc_start = frame.point(arc_end_u, arc_end_v)
            arc_end = frame.point(arc_end_u, -arc_end_v)
            arc_center = frame.point(arc_center_u, 0.0)
            if math.dist(arc_start, arc_end) > COINCIDENT_NM:
                arc_id = f"{prefix_id}.cathode"
                items.append(
                    PlacedStroke(
                        layer=spec.name,
                        net=None,
                        kind="capacitor_plate",
                        id=arc_id,
                        source=None,
                        start=arc_start,
                        end=arc_end,
                        center=arc_center,
                        clockwise=(not frame.is_right_handed),
                        width=line_w * 1.15,
                        cap="round",
                        layer_key=spec.key,
                    )
                )
                styles[arc_id] = stroke_style

            # Off-axis '+' mark beside anode plate on the positive side
            if cfg.show_plus_sign:
                avail_u = half_u - plate_u - 1.5 * line_w
                plus_arm = min(0.16 * plate_scale, 0.28 * avail_u)
                if plus_arm >= 25_000.0:
                    plus_u = -plate_u - 1.4 * line_w - plus_arm * 1.25
                    plus_u = max(plus_u, -half_u + 0.5 * line_w + plus_arm)
                    plus_v = min(0.52 * plate_scale, 0.46 * frame.span - plus_arm)
                    plus_w = max(line_w * 0.78, 25_000.0)
                    for seg_idx, pts in enumerate(
                        (
                            [
                                frame.point(plus_u - plus_arm, plus_v),
                                frame.point(plus_u + plus_arm, plus_v),
                            ],
                            [
                                frame.point(plus_u, plus_v - plus_arm),
                                frame.point(plus_u, plus_v + plus_arm),
                            ],
                        )
                    ):
                        for st in polyline_strokes(
                            pts,
                            width_nm=plus_w,
                            layer_name=spec.name,
                            layer_key=spec.key,
                            kind="capacitor_plus",
                            id_prefix=f"{prefix_id}.plus{seg_idx}",
                        ):
                            items.append(st)
                            styles[st.id] = stroke_style
        else:
            # Non-polarized: twin parallel plates at u = +/-plate_u, v in [-0.68, +0.68] * plate_scale
            plate_h = 0.68 * plate_scale
            for p_idx, u_pos in enumerate((-plate_u, plate_u)):
                for st in polyline_strokes(
                    [frame.point(u_pos, -plate_h), frame.point(u_pos, plate_h)],
                    width_nm=line_w * 1.15,
                    layer_name=spec.name,
                    layer_key=spec.key,
                    kind="capacitor_plate",
                    id_prefix=f"{prefix_id}.plate{p_idx}",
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
