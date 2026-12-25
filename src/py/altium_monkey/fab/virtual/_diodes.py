"""Virtual diode orientation layers (``DIODES_TOP``, ``DIODES_BOTTOM``).

Resolution precedence per fitted component on the requested side:
1. Per-component config override (``diodes.overrides.<ref>``)
2. Footprint / component parameters on ``FabComponent.parameters``:
   - ``CATHODE_PAD`` (if present, skips auto-detection heuristics; value
     ``"none"``/``"false"``/``"off"`` suppresses the glyph)
   - optional ``ANODE_PAD``
   - optional ``DIODE_TYPE`` (``normal``, ``led``, ``schottky``, ``zener``, ``tvs``, ``bidirectional_tvs``)
   - optional ``DIODE_COLOR`` (hex ``#RRGGBB`` or named colour for SVG shading)
3. Auto-detection heuristics (only when neither override nor ``CATHODE_PAD``
   parameter decided the component):
   - 2-terminal fitted part matching ``designator_prefixes`` (e.g. ``D1``, ``LED2``)
     or ``keywords`` across description, comment, footprint, and parameters
   - Pad name polarity hints (``K/C/CATHODE/-`` vs ``A/ANODE/+``), falling back
     to ``default_cathode_pad`` (default ``"2"``)

Glyph geometry follows PCBE's ``terminal_presentation_geometry.rs``:
- axis shaft, filled triangle pointing anode -> cathode, subtype-specific
  cathode bar (straight / Schottky S-hook / Zener angled / TVS), and LED rays
  (graphical only, strictly bounded between pads so inline diodes never overlap;
  ``A``/``K`` pad labels live on ``PIN1_TOP`` / ``PIN1_BOTTOM``).
- Monochrome in Gerber and SVG ``color_mode="monochrome"``; shaded fill +
  dark outline + white contrast halo in SVG ``color_mode="shaded"``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from msgspec import UNSET

from altium_monkey.fab._view_items import layer_items
from altium_monkey.fab.geometry.placed import (
    COINCIDENT_NM,
    PlacedArea,
    PlacedCapsule,
    PlacedDisk,
    PlacedItem,
    PlacedLand,
    PlacedLayer,
    PlacedOutline,
    PlacedPoint,
    PlacedRect,
    PlacedShape,
    PlacedStroke,
)

from ._params import EffectiveComponentParams, VirtualDiagnosticCollector
from ._passives import polyline_strokes as _polyline_strokes, terminal_lands
from ._types import (
    VIRTUAL_LAYER_SPECS,
    DiodeOverride,
    DiodeType,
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

_PREFIX_RE = re.compile(r"^([A-Za-z]+)\d")
_HEX_COLOR_RE = re.compile(r"^#([0-9A-Fa-f]{6})$")

_CATHODE_TOKENS = frozenset({"K", "C", "CATHODE", "CAT", "-"})
_ANODE_TOKENS = frozenset({"A", "ANODE", "ANO", "+"})
_SUPPRESS_VALUES = frozenset({"none", "false", "off", "no", "0", "disable", "disabled"})

# PCBE proportions from terminal_presentation.rs / terminal_presentation_geometry.rs
_SYMBOL_HALF_WIDTH_RATIO = 1.0 / 6.0
_LINE_WIDTH_RATIO = 0.35
_MIN_LINE_WIDTH_NM = 35_000.0
_MIN_RAY_WIDTH_NM = 25_000.0

_NAMED_COLORS: dict[str, str] = {
    "red": "#E11D48",
    "green": "#16A34A",
    "emerald": "#10B981",
    "blue": "#2563EB",
    "yellow": "#EAB308",
    "amber": "#EA580C",
    "orange": "#F97316",
    "white": "#64748B",
    "warm white": "#D97706",
    "cool white": "#0EA5E9",
    "cyan": "#06B6D4",
    "teal": "#007C83",
    "purple": "#7C3AED",
    "violet": "#7C3AED",
    "magenta": "#DB2777",
    "pink": "#EC4899",
    "ir": "#7C2D12",
    "infrared": "#7C2D12",
    "uv": "#6D28D9",
    "ultraviolet": "#6D28D9",
    "black": "#111827",
}

# Aligned with cli/pcb-engine/src/autodoc_diode_palette.rs (fill, stroke)
_SUBTYPE_DEFAULT_PALETTE: dict[DiodeType, tuple[str, str]] = {
    "normal": ("#E67E22", "#9C4A09"),
    "schottky": ("#007C83", "#005A60"),
    "zener": ("#C16B00", "#874B00"),
    "tvs": ("#8E44AD", "#623075"),
    "bidirectional_tvs": ("#8E44AD", "#623075"),
    "led": ("#74BC00", "#487400"),
}


@dataclass(frozen=True, slots=True)
class ResolvedDiode:
    component: FabComponent
    ref: str
    anode_pins: tuple[FabComponentPin, ...]
    cathode_pins: tuple[FabComponentPin, ...]
    diode_type: DiodeType
    fill_color: str
    stroke_color: str


def _darken_hex(hex_color: str, factor: float = 0.62) -> str:
    match = _HEX_COLOR_RE.match(hex_color.strip())
    if not match:
        return "#111827"
    raw = match.group(1)
    r = max(0, min(255, int(int(raw[0:2], 16) * factor)))
    g = max(0, min(255, int(int(raw[2:4], 16) * factor)))
    b = max(0, min(255, int(int(raw[4:6], 16) * factor)))
    return f"#{r:02X}{g:02X}{b:02X}"


def _parse_color(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if _HEX_COLOR_RE.match(cleaned):
        return cleaned.upper()
    return _NAMED_COLORS.get(cleaned.lower())


def _normalize_diode_type(raw: str | None) -> DiodeType | None:
    if raw is None:
        return None
    tok = raw.strip().lower()
    if not tok:
        return None
    if tok in {
        "normal",
        "diode",
        "generic",
        "rectifier",
        "switching",
        "signal",
        "standard",
    }:
        return "normal"
    if tok in {"led", "light_emitting", "light-emitting", "light emitting"}:
        return "led"
    if tok in {"schottky", "sbd"}:
        return "schottky"
    if tok in {"zener"}:
        return "zener"
    if tok in {
        "bidirectional_tvs",
        "bidirectional-tvs",
        "tvs_bi",
        "tvs-bi",
        "bi_tvs",
        "bi-tvs",
        "bidir_tvs",
        "bidir-tvs",
        "tvs_bidir",
        "tvs-bidir",
        "tvs_bidirectional",
        "tvs-bidirectional",
        "bidirectional",
    }:
        return "bidirectional_tvs"
    if tok in {"tvs", "esd", "transient"}:
        return "tvs"
    return None


def _component_text_blob(
    component: FabComponent, effective: EffectiveComponentParams
) -> str:
    parts: list[str] = []
    for value in (
        component.designator,
        component.output_designator,
        component.description,
        component.comment,
        component.footprint,
        *(val for _, val in effective.all_params()),
        *effective.text_blob_extras(),
    ):
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
    return " ".join(parts)


def _has_word_token(blob_lower: str, keyword: str) -> bool:
    kw = keyword.strip().lower()
    if not kw:
        return False
    # Prefix/word boundary check so "led" does not match "enabled" or "drilled".
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z])", blob_lower))


_JEDEC_BIDIR_TVS_FAMILIES: tuple[str, ...] = (
    "smaj",
    "smbj",
    "smcj",
    "smdj",
    "smlj",
    "p4sma",
    "p6smb",
    "1.5smc",
    "p4ke",
    "p6ke",
    "1.5ke",
    "5kp",
    "15kp",
    "tpsma",
    "tpsmb",
    "tpsmc",
    "tpsmd",
    "sm4t",
    "sm6t",
    "sm15t",
    "sma6j",
    "smb10j",
)
_JEDEC_BIDIR_TVS_TAILS: frozenset[str] = frozenset(
    {"", "q", "h", "he3", "m3", "hm3", "tr", "13", "e3"}
)


def _has_np_suffix_token(blob_lower: str) -> bool:
    for needle in ("_np", "-np"):
        start = 0
        while True:
            idx = blob_lower.find(needle, start)
            if idx == -1:
                break
            end = idx + len(needle)
            if end == len(blob_lower) or not (
                blob_lower[end].isascii() and blob_lower[end].isalnum()
            ):
                return True
            start = idx + 1
    return False


def _is_jedec_bidir_tvs_token(tok: str) -> bool:
    rest: str | None = None
    for family in _JEDEC_BIDIR_TVS_FAMILIES:
        if tok.startswith(family):
            rest = tok[len(family) :]
            break
    if rest is None:
        return False
    n = len(rest)
    i = 0
    while i < n and rest[i].isascii() and rest[i].isdigit():
        i += 1
    if i == 0:
        return False
    if i < n and rest[i] in (".", "v"):
        i += 1
        frac_start = i
        while i < n and rest[i].isascii() and rest[i].isdigit():
            i += 1
        if i == frac_start:
            return False
    if i >= n or rest[i] != "c":
        return False
    tail = rest[i + 1 :]
    after_a = tail[1:] if tail.startswith("a") else tail
    return after_a in _JEDEC_BIDIR_TVS_TAILS


def _is_bidirectional_tvs_text(blob_lower: str) -> bool:
    if "unidirectional" in blob_lower or "uni-directional" in blob_lower:
        return False
    if (
        "bidirectional" in blob_lower
        or "bi-directional" in blob_lower
        or "bi-dir" in blob_lower
        or "non-polarized" in blob_lower
        or "non_polarized" in blob_lower
        or "non polarized" in blob_lower
        or _has_np_suffix_token(blob_lower)
        or _has_word_token(blob_lower, "bidir")
        or _has_word_token(blob_lower, "bi_tvs")
        or _has_word_token(blob_lower, "bidir_tvs")
        or _has_word_token(blob_lower, "tvs_bi")
        or _has_word_token(blob_lower, "tvs_bidir")
        or _has_word_token(blob_lower, "bidirectional_tvs")
        or _has_word_token(blob_lower, "tvs_bidirectional")
    ):
        return True
    return any(
        _is_jedec_bidir_tvs_token(tok)
        for tok in re.split(r"[^a-z0-9.]+", blob_lower)
        if tok
    )


def _infer_diode_type(ref: str, blob: str) -> DiodeType:
    blob_lower = blob.lower()
    if ref.upper().startswith("LED") or _has_word_token(blob_lower, "led"):
        return "led"
    if any(
        _has_word_token(blob_lower, kw)
        for kw in ("schottky", "sbd", "bat54", "ss14", "ss24", "ss34", "mbr")
    ):
        return "schottky"
    if any(_has_word_token(blob_lower, kw) for kw in ("zener", "mmbz", "bzt", "bzx")):
        return "zener"
    if (
        any(
            _has_word_token(blob_lower, kw)
            for kw in ("tvs", "esd", "smaj", "smbj", "smcj", "pesd")
        )
        or "surge suppressor" in blob_lower
        or "transient voltage" in blob_lower
        or _is_bidirectional_tvs_text(blob_lower)
    ):
        if _is_bidirectional_tvs_text(blob_lower):
            return "bidirectional_tvs"
        return "tvs"
    return "normal"


def _infer_led_color(blob: str) -> str | None:
    blob_lower = blob.lower()
    for token in (
        "warm white",
        "cool white",
        "infrared",
        "ultraviolet",
        "emerald",
        "amber",
        "orange",
        "yellow",
        "green",
        "blue",
        "cyan",
        "purple",
        "violet",
        "magenta",
        "pink",
        "white",
        "red",
        "ir",
        "uv",
    ):
        if _has_word_token(blob_lower, token):
            return _NAMED_COLORS[token]
    return None


def _split_pins_by_name(
    pins: tuple[FabComponentPin, ...], pad_spec: str
) -> tuple[tuple[FabComponentPin, ...], tuple[FabComponentPin, ...]]:
    wanted = {tok.strip().casefold() for tok in pad_spec.split(",") if tok.strip()}
    matched = tuple(p for p in pins if p.name.strip().casefold() in wanted)
    others = tuple(p for p in pins if p.name.strip().casefold() not in wanted)
    return matched, others


def _is_suppressed_value(value: str | None) -> bool:
    return value is not None and value.strip().lower() in _SUPPRESS_VALUES


def _resolve_diode_pad_specs(
    component: FabComponent,
    options: VirtualLayerOptions,
    override: DiodeOverride | None,
    has_semantic_override: bool,
    effective: EffectiveComponentParams,
    blob: str,
    unique_names: set[str],
    prefixes: frozenset[str],
) -> tuple[bool, str | None, str | None, str | None]:
    cfg = options.diodes
    cathode_param_val = effective.raw_value(cfg.cathode_parameter)
    anode_param_val = effective.raw_value(cfg.anode_parameter)
    type_param_val = effective.raw_value(cfg.type_parameter)

    if override is not None and _is_suppressed_value(override.diode_type):
        return False, None, None, type_param_val
    if not has_semantic_override and _is_suppressed_value(type_param_val):
        return False, None, None, type_param_val

    if override is not None and (
        override.cathode_pad is not None or override.anode_pad is not None
    ):
        if _is_suppressed_value(override.cathode_pad) or _is_suppressed_value(
            override.anode_pad
        ):
            return False, None, None, type_param_val
        return True, override.cathode_pad, override.anode_pad, type_param_val

    if cathode_param_val is not None or (
        anode_param_val is not None and len(unique_names) == 2
    ):
        if _is_suppressed_value(cathode_param_val) or _is_suppressed_value(
            anode_param_val
        ):
            return False, None, None, type_param_val
        return True, cathode_param_val, anode_param_val, type_param_val

    if len(unique_names) != 2:
        return False, None, None, type_param_val
    explicit_type = _normalize_diode_type(type_param_val) is not None
    prefix = designator_prefix(component)
    prefix_hit = prefix in prefixes
    other_prefixes = (
        *options.capacitors.designator_prefixes,
        *options.inductors.designator_prefixes,
        *options.resistors.designator_prefixes,
    )
    blocked_by_family = is_other_component_family_prefix(
        prefix, own_prefixes=prefixes, other_prefixes=other_prefixes
    )
    blob_lower = blob.lower()
    keyword_hit = (
        False
        if blocked_by_family
        else any(_has_word_token(blob_lower, kw) for kw in cfg.keywords)
    )
    if not (prefix_hit or keyword_hit or explicit_type or has_semantic_override):
        return False, None, None, type_param_val
    return True, None, None, type_param_val


def _resolve_diode_pin_groups(
    pins: tuple[FabComponentPin, ...],
    cathode_spec: str | None,
    anode_spec: str | None,
    effective: EffectiveComponentParams,
    options: VirtualLayerOptions,
) -> tuple[tuple[FabComponentPin, ...], tuple[FabComponentPin, ...]]:
    cfg = options.diodes
    if cathode_spec is not None:
        cathodes, rest = _split_pins_by_name(pins, cathode_spec)
        if anode_spec is not None:
            anodes, _ = _split_pins_by_name(pins, anode_spec)
        else:
            anodes = rest
        return cathodes, anodes
    if anode_spec is not None:
        anodes, cathodes = _split_pins_by_name(pins, anode_spec)
        return cathodes, anodes

    pos_raw = effective.raw_value(options.pin1.positive_parameter)
    neg_raw = effective.raw_value(options.pin1.negative_parameter)
    pos_spec = None if _is_suppressed_value(pos_raw) else pos_raw
    neg_spec = None if _is_suppressed_value(neg_raw) else neg_raw
    if pos_spec is not None and neg_spec is not None:
        anodes, _ = _split_pins_by_name(pins, pos_spec)
        cathodes, _ = _split_pins_by_name(pins, neg_spec)
        return cathodes, anodes
    if pos_spec is not None:
        anodes, cathodes = _split_pins_by_name(pins, pos_spec)
        return cathodes, anodes
    if neg_spec is not None:
        return _split_pins_by_name(pins, neg_spec)

    cathode_tokens = (
        frozenset(
            tok.strip().upper() for tok in cfg.cathode_pad_names if tok and tok.strip()
        )
        or _CATHODE_TOKENS
    )
    token_cathodes = tuple(p for p in pins if p.name.strip().upper() in cathode_tokens)
    token_anodes = tuple(p for p in pins if p.name.strip().upper() in _ANODE_TOKENS)
    if token_cathodes and token_anodes:
        return token_cathodes, token_anodes
    return _split_pins_by_name(pins, cfg.default_cathode_pad)


def _resolve_diode(
    component: FabComponent,
    options: VirtualLayerOptions,
    overrides: Mapping[str, DiodeOverride],
    prefixes: frozenset[str],
    *,
    view: FabView | None = None,
    collector: VirtualDiagnosticCollector | None = None,
) -> ResolvedDiode | None:
    if not component.fitted:
        return None
    pins = component.pins
    if isinstance(pins, type(UNSET)) or len(pins) < 2:
        return None

    cfg = options.diodes
    ref = (
        component.output_designator
        if isinstance(component.output_designator, str) and component.output_designator
        else component.designator
    ).strip()
    effective = EffectiveComponentParams(
        view, component, options.parameter_source, collector
    )
    blob = _component_text_blob(component, effective)
    override = lookup_designator_override(overrides, component)
    has_semantic_override = override is not None and (
        override.cathode_pad is not None
        or override.anode_pad is not None
        or override.diode_type is not None
        or override.color is not None
    )
    unique_names = {p.name.strip().casefold() for p in pins if p.name.strip()}
    ok, cathode_spec, anode_spec, type_param_val = _resolve_diode_pad_specs(
        component,
        options,
        override,
        has_semantic_override,
        effective,
        blob,
        unique_names,
        prefixes,
    )
    if not ok:
        return None

    diode_type: DiodeType = (
        _normalize_diode_type(override.diode_type if override else None)
        or _normalize_diode_type(type_param_val)
        or _infer_diode_type(ref, blob)
    )

    cathodes, anodes = _resolve_diode_pin_groups(
        pins, cathode_spec, anode_spec, effective, options
    )
    if (
        (not cathodes or not anodes)
        and diode_type == "bidirectional_tvs"
        and len(unique_names) == 2
    ):
        first_name = next((p.name.strip() for p in pins if p.name.strip()), None)
        if first_name is not None:
            anodes, cathodes = _split_pins_by_name(pins, first_name)
    if not cathodes or not anodes:
        return None

    color_param_val = effective.raw_value(cfg.color_parameter)
    explicit_color = (
        _parse_color(override.color if override else None)
        or _parse_color(color_param_val)
        or (_infer_led_color(blob) if diode_type == "led" else None)
    )
    if explicit_color is not None:
        fill_color = explicit_color
        stroke_color = _darken_hex(fill_color)
    else:
        fill_color, stroke_color = _SUBTYPE_DEFAULT_PALETTE[diode_type]

    return ResolvedDiode(
        component=component,
        ref=ref,
        anode_pins=anodes,
        cathode_pins=cathodes,
        diode_type=diode_type,
        fill_color=fill_color,
        stroke_color=stroke_color,
    )


def resolve_diode_component(
    component: FabComponent,
    options: VirtualLayerOptions,
    *,
    overrides: Mapping[str, DiodeOverride] | None = None,
    prefixes: frozenset[str] | None = None,
    view: FabView | None = None,
    collector: VirtualDiagnosticCollector | None = None,
) -> ResolvedDiode | None:
    """Resolve whether ``component`` is a diode and return its anode/cathode pins."""
    cfg = options.diodes
    ov = overrides if overrides is not None else cfg.overrides
    pf = (
        prefixes
        if prefixes is not None
        else frozenset(p.strip().upper() for p in cfg.designator_prefixes if p.strip())
    )
    return _resolve_diode(component, options, ov, pf, view=view, collector=collector)


def _shape_bounds(shape: PlacedShape) -> tuple[float, float, float, float]:
    if isinstance(shape, PlacedDisk):
        cx, cy = shape.center
        r = shape.radius
        return (cx - r, cy - r, cx + r, cy + r)
    if isinstance(shape, PlacedCapsule):
        r = shape.radius
        return (
            min(shape.start[0], shape.end[0]) - r,
            min(shape.start[1], shape.end[1]) - r,
            max(shape.start[0], shape.end[0]) + r,
            max(shape.start[1], shape.end[1]) + r,
        )
    if isinstance(shape, PlacedRect):
        xs = [c[0] for c in shape.corners]
        ys = [c[1] for c in shape.corners]
        return (min(xs), min(ys), max(xs), max(ys))
    assert isinstance(shape, PlacedOutline)
    xs: list[float] = []
    ys: list[float] = []
    for piece in shape.pieces:
        pt = piece if isinstance(piece, tuple) else piece.point_at(0.0)
        xs.append(pt[0])
        ys.append(pt[1])
    return (min(xs), min(ys), max(xs), max(ys)) if xs else (0.0, 0.0, 0.0, 0.0)


def _pin_point(
    pin: FabComponentPin,
    lands_by_owner: dict[str, PlacedLand],
    lands_by_pin: dict[tuple[str, str], PlacedLand],
    comp_id: str,
    hole_centers: dict[str, PlacedPoint],
) -> PlacedPoint | None:
    owner_id = pin.owner if isinstance(pin.owner, str) else None
    land = (lands_by_owner.get(owner_id) if owner_id else None) or lands_by_pin.get(
        (comp_id, pin.name.strip().casefold())
    )
    if land is not None:
        b = _shape_bounds(land.shape)
        return (0.5 * (b[0] + b[2]), 0.5 * (b[1] + b[3]))
    if owner_id and owner_id in hole_centers:
        return hole_centers[owner_id]
    return None


def _frame_point(
    a: PlacedPoint,
    u: PlacedPoint,
    p: PlacedPoint,
    along: float,
    normal: float,
) -> PlacedPoint:
    # Matches PCBE terminal_presentation_geometry.rs::Frame::point
    return (
        a[0] + u[0] * along - p[0] * normal,
        a[1] + u[1] * along - p[1] * normal,
    )


def _collect_diode_pad_indexes(
    view: FabView,
    side: Literal["top", "bottom"],
) -> tuple[
    dict[str, PlacedLand],
    dict[tuple[str, str], PlacedLand],
    dict[str, list[PlacedLand]],
    dict[str, PlacedPoint],
]:
    copper_key = "TOP" if side == "top" else "BOTTOM"
    placements = view.placements()
    comp_ids = {c.id: c.id for c in placements}
    lands_by_owner: dict[str, PlacedLand] = {}
    lands_by_pin: dict[tuple[str, str], PlacedLand] = {}
    lands_by_comp: dict[str, list[PlacedLand]] = {}
    for item in layer_items(view, copper_key, comp_ids).items:
        if isinstance(item, PlacedLand):
            if item.id:
                lands_by_owner.setdefault(item.id, item)
            if item.component:
                lands_by_comp.setdefault(item.component, []).append(item)
                if item.pin is not None:
                    lands_by_pin.setdefault(
                        (item.component, item.pin.strip().casefold()), item
                    )

    from altium_monkey.fab.geometry.placed import shape_from_geometry
    from altium_monkey.geom.generated import GeomAffine2D

    hole_centers: dict[str, PlacedPoint] = {}
    for hole in view.holes():
        placement = (
            hole.placement
            if isinstance(hole.placement, GeomAffine2D)
            else GeomAffine2D.identity()
        )
        try:
            b = _shape_bounds(shape_from_geometry(hole.shape, placement))
        except Exception:  # noqa: BLE001
            continue
        center = (0.5 * (b[0] + b[2]), 0.5 * (b[1] + b[3]))
        hole_centers[hole.id] = center
        if not isinstance(hole.source, type(UNSET)) and hole.source:
            hole_centers[hole.source] = center
    return lands_by_owner, lands_by_pin, lands_by_comp, hole_centers


def _diode_glyph_frame(
    comp: FabComponent,
    resolved: ResolvedDiode,
    side: Literal["top", "bottom"],
    lands_by_owner: dict[str, PlacedLand],
    lands_by_pin: dict[tuple[str, str], PlacedLand],
    lands_by_comp: dict[str, list[PlacedLand]],
    hole_centers: dict[str, PlacedPoint],
) -> tuple[PlacedPoint, PlacedPoint, PlacedPoint, float, float] | None:
    a_pts = [
        pt
        for pin in resolved.anode_pins
        if (pt := _pin_point(pin, lands_by_owner, lands_by_pin, comp.id, hole_centers))
        is not None
    ]
    c_pts = [
        pt
        for pin in resolved.cathode_pins
        if (pt := _pin_point(pin, lands_by_owner, lands_by_pin, comp.id, hole_centers))
        is not None
    ]
    if not a_pts or not c_pts:
        return None

    a = (
        sum(pt[0] for pt in a_pts) / len(a_pts),
        sum(pt[1] for pt in a_pts) / len(a_pts),
    )
    c = (
        sum(pt[0] for pt in c_pts) / len(c_pts),
        sum(pt[1] for pt in c_pts) / len(c_pts),
    )
    dx, dy = c[0] - a[0], c[1] - a[1]
    length = math.hypot(dx, dy)
    if not math.isfinite(length) or length < 100_000.0:
        return None
    u = (dx / length, dy / length)
    p = (-u[1], u[0])
    if side == "bottom":
        p = (-p[0], -p[1])

    active_lands = terminal_lands(
        (*resolved.anode_pins, *resolved.cathode_pins),
        lands_by_owner,
        lands_by_pin,
        comp.id,
    )
    span_lands = active_lands if active_lands else lands_by_comp.get(comp.id, [])
    if span_lands:
        bounds = [_shape_bounds(land.shape) for land in span_lands]
        min_x = min(b[0] for b in bounds)
        min_y = min(b[1] for b in bounds)
        max_x = max(b[2] for b in bounds)
        max_y = max(b[3] for b in bounds)
        corners = [(min_x, min_y), (min_x, max_y), (max_x, min_y), (max_x, max_y)]
        proj = [(x - a[0]) * p[0] + (y - a[1]) * p[1] for x, y in corners]
        span = max(max(proj) - min(proj), length * 0.55)
    else:
        span = length * 0.65
    return a, u, p, length, span


def _diode_triangle_specs(
    a: PlacedPoint,
    u: PlacedPoint,
    p: PlacedPoint,
    *,
    prefix_id: str,
    is_bidir: bool,
    base: float,
    tip: float,
    wing: float,
    mid: float,
    tri_h: float,
    half_gap: float,
    tip_off: float,
) -> tuple[tuple[str, tuple[PlacedPoint, PlacedPoint, PlacedPoint]], ...]:
    if is_bidir:
        return (
            (
                f"{prefix_id}.tri_l",
                (
                    _frame_point(a, u, p, mid - half_gap, -tri_h),
                    _frame_point(a, u, p, mid - half_gap, tri_h),
                    _frame_point(a, u, p, mid - tip_off, 0.0),
                ),
            ),
            (
                f"{prefix_id}.tri_r",
                (
                    _frame_point(a, u, p, mid + half_gap, tri_h),
                    _frame_point(a, u, p, mid + half_gap, -tri_h),
                    _frame_point(a, u, p, mid + tip_off, 0.0),
                ),
            ),
        )
    return (
        (
            f"{prefix_id}.tri",
            (
                _frame_point(a, u, p, base, wing),
                _frame_point(a, u, p, base, -wing),
                _frame_point(a, u, p, tip, 0.0),
            ),
        ),
    )


def _diode_bar_spec(
    resolved: ResolvedDiode,
    *,
    is_bidir: bool,
    tip: float,
    wing: float,
    mid: float,
    tip_off: float,
    bar_h: float,
    dangle: float,
    line_w: float,
    bidir_line_w: float,
    bar_style: VirtualItemStyle,
) -> tuple[list[tuple[str, list[tuple[float, float]]]], float, VirtualItemStyle]:
    if resolved.diode_type == "schottky":
        return (
            [
                (
                    "bar",
                    [
                        (tip - wing * 0.52, wing * 0.55),
                        (tip - wing * 0.52, wing),
                        (tip, wing),
                        (tip, -wing),
                        (tip + wing * 0.52, -wing),
                        (tip + wing * 0.52, -wing * 0.55),
                    ],
                )
            ],
            max(line_w * 0.85, _MIN_LINE_WIDTH_NM),
            VirtualItemStyle(
                stroke=resolved.stroke_color,
                halo_color="#FFFFFF",
                halo_width_nm=line_w * 1.5,
            ),
        )
    if resolved.diode_type in ("zener", "tvs"):
        return (
            [
                (
                    "bar",
                    [
                        (tip - wing * 0.36, wing * 1.18),
                        (tip, wing),
                        (tip, -wing),
                        (tip + wing * 0.36, -wing * 1.18),
                    ],
                )
            ],
            max(line_w * 0.85, _MIN_LINE_WIDTH_NM),
            VirtualItemStyle(
                stroke=resolved.stroke_color,
                halo_color="#FFFFFF",
                halo_width_nm=line_w * 1.5,
            ),
        )
    if is_bidir:
        x_l = mid - tip_off
        x_r = mid + tip_off
        return (
            [
                (
                    "bar_l",
                    [
                        (x_l + dangle, bar_h + dangle),
                        (x_l, bar_h),
                        (x_l, -bar_h),
                        (x_l - dangle, -bar_h - dangle),
                    ],
                ),
                (
                    "bar_r",
                    [
                        (x_r + dangle, bar_h + dangle),
                        (x_r, bar_h),
                        (x_r, -bar_h),
                        (x_r - dangle, -bar_h - dangle),
                    ],
                ),
            ],
            bidir_line_w,
            VirtualItemStyle(
                stroke=resolved.stroke_color,
                halo_color="#FFFFFF",
                halo_width_nm=bidir_line_w * 1.75,
            ),
        )
    return (
        [("bar", [(tip, wing), (tip, -wing)])],
        line_w * 1.25,
        bar_style,
    )


def _emit_diode_glyph(
    comp: FabComponent,
    resolved: ResolvedDiode,
    side: Literal["top", "bottom"],
    spec_name: str,
    spec_key: str,
    lands_by_owner: dict[str, PlacedLand],
    lands_by_pin: dict[tuple[str, str], PlacedLand],
    lands_by_comp: dict[str, list[PlacedLand]],
    hole_centers: dict[str, PlacedPoint],
    items: list[PlacedItem],
    styles: dict[str, VirtualItemStyle],
) -> None:
    frame = _diode_glyph_frame(
        comp,
        resolved,
        side,
        lands_by_owner,
        lands_by_pin,
        lands_by_comp,
        hole_centers,
    )
    if frame is None:
        return
    a, u, p, length, span = frame

    wing = min(length * _SYMBOL_HALF_WIDTH_RATIO, span * 0.43)
    line_w = max(wing * _LINE_WIDTH_RATIO, _MIN_LINE_WIDTH_NM)
    is_bidir = resolved.diode_type == "bidirectional_tvs"
    bidir_line_w = max(line_w * 0.42, _MIN_LINE_WIDTH_NM)
    shaft_w = bidir_line_w if is_bidir else line_w
    base = length / 3.0
    tip = length * 2.0 / 3.0
    prefix_id = f"diode.{comp.id}"

    stroke_style = VirtualItemStyle(
        stroke=resolved.stroke_color,
        halo_color="#FFFFFF",
        halo_width_nm=shaft_w * 2.0,
    )
    fill_style = VirtualItemStyle(
        fill=resolved.fill_color,
        stroke=resolved.stroke_color,
        halo_color="#FFFFFF",
        halo_width_nm=shaft_w * 2.0,
    )
    bar_style = VirtualItemStyle(
        stroke=resolved.stroke_color,
        halo_color="#FFFFFF",
        halo_width_nm=line_w * 2.25,
    )

    shaft_pts = [_frame_point(a, u, p, 0.0, 0.0), _frame_point(a, u, p, length, 0.0)]
    for st in _polyline_strokes(
        shaft_pts,
        width_nm=shaft_w,
        layer_name=spec_name,
        layer_key=spec_key,
        kind="diode_shaft",
        id_prefix=f"{prefix_id}.shaft",
    ):
        items.append(st)
        styles[st.id] = stroke_style

    mid = length * 0.5
    tri_h = 0.58 * wing
    tri_len = 2.0 * tri_h
    half_gap = 0.25 * tri_len
    tip_off = half_gap + tri_len
    bar_h = 1.20 * tri_h
    dangle = 0.80 * tri_h

    tri_specs = _diode_triangle_specs(
        a,
        u,
        p,
        prefix_id=prefix_id,
        is_bidir=is_bidir,
        base=base,
        tip=tip,
        wing=wing,
        mid=mid,
        tri_h=tri_h,
        half_gap=half_gap,
        tip_off=tip_off,
    )
    for tri_id, tri_pts in tri_specs:
        items.append(
            PlacedArea(
                layer=spec_name,
                net=None,
                kind="diode_body",
                id=tri_id,
                source=None,
                shape=PlacedOutline(pieces=tri_pts),
                layer_key=spec_key,
            )
        )
        styles[tri_id] = fill_style

    bar_polylines, bar_width, effective_bar_style = _diode_bar_spec(
        resolved,
        is_bidir=is_bidir,
        tip=tip,
        wing=wing,
        mid=mid,
        tip_off=tip_off,
        bar_h=bar_h,
        dangle=dangle,
        line_w=line_w,
        bidir_line_w=bidir_line_w,
        bar_style=bar_style,
    )
    for bar_suffix, bar_local in bar_polylines:
        bar_pts = [_frame_point(a, u, p, al, nm) for al, nm in bar_local]
        for st in _polyline_strokes(
            bar_pts,
            width_nm=bar_width,
            layer_name=spec_name,
            layer_key=spec_key,
            kind="diode_bar",
            id_prefix=f"{prefix_id}.{bar_suffix}",
        ):
            items.append(st)
            styles[st.id] = effective_bar_style

    if resolved.diode_type == "led":
        _emit_led_rays(
            a,
            u,
            p,
            length=length,
            line_w=line_w,
            stroke_color=resolved.stroke_color,
            spec_name=spec_name,
            spec_key=spec_key,
            prefix_id=prefix_id,
            items=items,
            styles=styles,
        )


def _emit_led_rays(
    a: PlacedPoint,
    u: PlacedPoint,
    p: PlacedPoint,
    *,
    length: float,
    line_w: float,
    stroke_color: str,
    spec_name: str,
    spec_key: str,
    prefix_id: str,
    items: list[PlacedItem],
    styles: dict[str, VirtualItemStyle],
) -> None:
    ray_style = VirtualItemStyle(
        stroke=stroke_color,
        halo_color="#FFFFFF",
        halo_width_nm=line_w,
    )
    ray_specs = (
        [
            (7.0 / 15.0, -1.0 / 5.0),
            (17.0 / 30.0, -3.0 / 10.0),
            (3.0 / 5.0, -1.0 / 5.0),
            (23.0 / 30.0, -11.0 / 30.0),
            (23.0 / 30.0, -3.0 / 10.0),
        ],
        [
            (7.0 / 15.0, -1.0 / 3.0),
            (17.0 / 30.0, -13.0 / 30.0),
            (3.0 / 5.0, -1.0 / 3.0),
            (23.0 / 30.0, -1.0 / 2.0),
            (23.0 / 30.0, -13.0 / 30.0),
        ],
        [(23.0 / 30.0, -11.0 / 30.0), (7.0 / 10.0, -11.0 / 30.0)],
        [(23.0 / 30.0, -1.0 / 2.0), (7.0 / 10.0, -1.0 / 2.0)],
    )
    ray_w = max(line_w * 0.5, _MIN_RAY_WIDTH_NM)
    for r_idx, local_pts in enumerate(ray_specs):
        world_pts = [
            _frame_point(a, u, p, rx * length, ry * length) for rx, ry in local_pts
        ]
        for st in _polyline_strokes(
            world_pts,
            width_nm=ray_w,
            layer_name=spec_name,
            layer_key=spec_key,
            kind="diode_led_ray",
            id_prefix=f"{prefix_id}.ray{r_idx}",
        ):
            items.append(st)
            styles[st.id] = ray_style


def build_diodes_layer(
    view: FabView,
    side: Literal["top", "bottom"],
    options: VirtualLayerOptions,
) -> VirtualLayerResult:
    """Build ``DIODES_TOP`` or ``DIODES_BOTTOM``."""
    key = "DIODES_TOP" if side == "top" else "DIODES_BOTTOM"
    spec = VIRTUAL_LAYER_SPECS[key]
    layer = PlacedLayer(spec.name, spec.role, spec.side)

    cfg = options.diodes
    overrides = {ref.strip().casefold(): entry for ref, entry in cfg.overrides.items()}
    prefixes = frozenset(
        p.strip().upper() for p in cfg.designator_prefixes if p.strip()
    )
    lands_by_owner, lands_by_pin, lands_by_comp, hole_centers = (
        _collect_diode_pad_indexes(view, side)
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
        resolved = _resolve_diode(
            comp, options, overrides, prefixes, view=view, collector=collector
        )
        if resolved is None:
            continue
        ov = lookup_designator_override(overrides, comp)
        if not resolve_component_visibility(
            comp,
            "diodes",
            options.visibility,
            override=(ov.enabled if ov is not None else None),
            visibility_mode=cfg.visibility_mode,
            view=view,
            parameter_source=options.parameter_source,
            collector=collector,
        ):
            continue
        start_len = len(items)
        _emit_diode_glyph(
            comp,
            resolved,
            side,
            spec.name,
            spec.key,
            lands_by_owner,
            lands_by_pin,
            lands_by_comp,
            hole_centers,
            items,
            styles,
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
