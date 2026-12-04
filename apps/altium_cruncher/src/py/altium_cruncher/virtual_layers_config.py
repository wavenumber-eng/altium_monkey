"""Shared ``virtual_layers`` configuration model, merging, and FabView option builder.

One canonical JSON/JSONC sub-structure (``VirtualLayersConfig`` in
``src/tsp/altium_cruncher/config/virtual-layers.tsp``) shared by ``acr fab``,
``acr gerbz``, ``acr ipc2581``, ``acr vdoc``, ``acr pcb-svg``, ``acr toon``,
``acr dr``, and MCO ``bake_virtual_layers`` operations.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

if TYPE_CHECKING:
    from altium_monkey.fab.virtual import (
        AssemblyHlrCache,
        GeometerProgressCallback,
        VirtualLayerOptions,
    )

VirtualFontMode = Literal["stroke", "truetype"]
VirtualStrokeFont = Literal["sans_serif", "serif", "default"]
VirtualCutoutScope = Literal["interior", "all"]
VirtualColorMode = Literal["monochrome", "shaded"]
VirtualPin1Style = Literal["dot", "square", "pad", "pin_label"]
VirtualPadLabelOrientation = Literal["pad", "orthogonal", "upright"]
VirtualDnpMode = Literal["omit", "crossout"]
VirtualParameterSource = Literal["pcb_then_schematic", "pcb_only"]
VirtualResistorStyle = Literal["zigzag", "box"]
VirtualAssemblyOutlineDetail = Literal["simple", "detail", "bounding_box"]
VirtualBasicVisibilityMode = Literal["all", "explicit"]
VirtualPolarityVisibilityMode = Literal["all", "polarized_only", "explicit"]

_VIRTUAL_LAYER_FAMILY_KEYS: tuple[str, ...] = (
    "cutouts",
    "pin1",
    "diodes",
    "capacitors",
    "inductors",
    "resistors",
    "assembly_outlines",
    "assembly_designators",
    "pad_labels",
)


@dataclass(frozen=True, slots=True)
class CutoutSettings:
    """Virtual board-cutout callout layer settings."""

    enabled: bool = True
    on_profile: bool = True
    scope: VirtualCutoutScope = "interior"
    hatch: bool = True
    hatch_angle_deg: float = 45.0
    hatch_pitch_mm: float = 1.0
    label: str = "CUTOUT"
    outline_width_mm: float = 0.15
    hatch_line_width_mm: float = 0.08
    label_max_font_size_mm: float = 4.0
    label_fill_ratio: float = 0.72
    label_rotation_min_gain: float = 0.25
    color_mode: VirtualColorMode = "shaded"


@dataclass(frozen=True, slots=True)
class Pin1OverrideSettings:
    """Per-component Pin 1 and polarity override (``enabled=None`` is semantic-only)."""

    enabled: bool | None = None
    pad: str | None = None
    style: VirtualPin1Style | None = None
    knockout: bool | None = None
    symbol: str | None = None
    positive_pad: str | None = None
    negative_pad: str | None = None


@dataclass(frozen=True, slots=True)
class Pin1Settings:
    """Virtual Pin 1 marker layer settings."""

    enabled: bool = True
    visibility_mode: VirtualBasicVisibilityMode = "all"
    pad_parameter: str = "PIN1_PAD"
    positive_parameter: str = "POSITIVE_PAD"
    negative_parameter: str = "NEGATIVE_PAD"
    exclude_designator_prefixes: tuple[str, ...] = ("R", "C", "L")
    exclude_two_pin_prefixes: tuple[str, ...] = ("X", "Y")
    diode_ak_labels: bool = True
    style: VirtualPin1Style = "dot"
    knockout: bool = False
    grid_pad_fill: bool = True
    dot_diameter_mm: float | None = None
    min_dot_diameter_mm: float = 0.40
    max_dot_diameter_mm: float = 0.90
    cap_polarity_labels: bool = True
    inductor_polarity_markers: bool = True
    label_orientation: VirtualPadLabelOrientation = "pad"
    color_mode: VirtualColorMode = "shaded"
    overrides: dict[str, Pin1OverrideSettings] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DiodeOverrideSettings:
    """Per-component diode polarity and style override (``enabled=None`` is semantic-only)."""

    enabled: bool | None = None
    cathode_pad: str | None = None
    anode_pad: str | None = None
    diode_type: str | None = None
    color: str | None = None


@dataclass(frozen=True, slots=True)
class DiodeSettings:
    """Virtual diode polarity orientation layer settings."""

    enabled: bool = True
    visibility_mode: VirtualBasicVisibilityMode = "all"
    cathode_parameter: str = "CATHODE_PAD"
    anode_parameter: str = "ANODE_PAD"
    type_parameter: str = "DIODE_TYPE"
    color_parameter: str = "DIODE_COLOR"
    default_cathode_pad: str = "2"
    cathode_pad_names: tuple[str, ...] = ("K", "C", "CAT", "CATHODE", "NEG", "-")
    color_mode: VirtualColorMode = "shaded"
    designator_prefixes: tuple[str, ...] = ("D", "LED")
    keywords: tuple[str, ...] = ("diode", "led", "schottky", "tvs", "zener", "1n")
    overrides: dict[str, DiodeOverrideSettings] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CapacitorOverrideSettings:
    """Per-component capacitor polarity and style override (``enabled=None`` is semantic-only)."""

    enabled: bool | None = None
    positive_pad: str | None = None
    negative_pad: str | None = None
    polarized: bool | None = None
    color: str | None = None


@dataclass(frozen=True, slots=True)
class CapacitorSettings:
    """Virtual capacitor symbol layer settings."""

    enabled: bool = False
    visibility_mode: VirtualPolarityVisibilityMode = "polarized_only"
    positive_parameter: str = "POSITIVE_PAD"
    negative_parameter: str = "NEGATIVE_PAD"
    type_parameter: str = "CAPACITOR_TYPE"
    color_parameter: str = "CAPACITOR_COLOR"
    default_positive_pad: str = "1"
    include_non_polarized: bool = False
    show_plus_sign: bool = True
    color_mode: VirtualColorMode = "shaded"
    designator_prefixes: tuple[str, ...] = ("C",)
    keywords: tuple[str, ...] = (
        "capacitor",
        "tantalum",
        "tant",
        "electrolytic",
        "elec",
        "supercap",
        "polymer",
    )
    overrides: dict[str, CapacitorOverrideSettings] = field(default_factory=dict)

    @property
    def effective_visibility_mode(self) -> VirtualPolarityVisibilityMode:
        if self.visibility_mode == "polarized_only" and self.include_non_polarized:
            return "all"
        return self.visibility_mode


@dataclass(frozen=True, slots=True)
class InductorOverrideSettings:
    """Per-component inductor polarity and style override (``enabled=None`` is semantic-only)."""

    enabled: bool | None = None
    polarity_pad: str | None = None
    polarized: bool | None = None
    color: str | None = None


@dataclass(frozen=True, slots=True)
class InductorSettings:
    """Virtual inductor symbol layer settings."""

    enabled: bool = False
    visibility_mode: VirtualPolarityVisibilityMode = "polarized_only"
    polarity_parameter: str = "INDUCTOR_POLARITY_PAD"
    pin1_fallback_parameter: str = "PIN1_PAD"
    type_parameter: str = "INDUCTOR_TYPE"
    color_parameter: str = "INDUCTOR_COLOR"
    include_non_polarized: bool = False
    color_mode: VirtualColorMode = "shaded"
    designator_prefixes: tuple[str, ...] = ("L", "FB", "IND")
    keywords: tuple[str, ...] = ("inductor", "choke", "ferrite", "coil")
    overrides: dict[str, InductorOverrideSettings] = field(default_factory=dict)

    @property
    def effective_visibility_mode(self) -> VirtualPolarityVisibilityMode:
        if self.visibility_mode == "polarized_only" and self.include_non_polarized:
            return "all"
        return self.visibility_mode


@dataclass(frozen=True, slots=True)
class ResistorOverrideSettings:
    """Per-component resistor style and colour override (``enabled=None`` is semantic-only)."""

    enabled: bool | None = None
    style: VirtualResistorStyle | None = None
    color: str | None = None


@dataclass(frozen=True, slots=True)
class ResistorSettings:
    """Virtual resistor symbol layer settings."""

    enabled: bool = False
    visibility_mode: VirtualBasicVisibilityMode = "all"
    style: VirtualResistorStyle = "zigzag"
    style_parameter: str = "RESISTOR_STYLE"
    color_parameter: str = "RESISTOR_COLOR"
    color_mode: VirtualColorMode = "shaded"
    designator_prefixes: tuple[str, ...] = ("R",)
    keywords: tuple[str, ...] = (
        "resistor",
        "shunt",
        "thermistor",
        "ntc",
        "ptc",
        "varistor",
    )
    overrides: dict[str, ResistorOverrideSettings] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AssemblyOutlineOverrideSettings:
    """Per-component assembly outline visibility and detail override."""

    enabled: bool | None = None
    detail: VirtualAssemblyOutlineDetail | None = None


@dataclass(frozen=True, slots=True)
class AssemblyOutlineSettings:
    """Virtual assembly HLR component outline layer settings."""

    enabled: bool = True
    visibility_mode: VirtualBasicVisibilityMode = "all"
    detail: VirtualAssemblyOutlineDetail = "simple"
    stroke_width_mm: float = 0.12
    detail_stroke_width_mm: float = 0.08
    dnp_crossout_stroke_width_mm: float | None = None
    overrides: dict[str, AssemblyOutlineOverrideSettings] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AssemblyDesignatorSettings:
    """Virtual assembly designator layer settings."""

    enabled: bool = True
    visibility_mode: VirtualBasicVisibilityMode = "all"
    min_font_size_mm: float = 0.08
    max_font_size_mm: float = 2.4
    fill_ratio: float = 0.78
    oblique_min_aspect_ratio: float = 1.2
    overrides: dict[str, bool] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PadLabelSettings:
    """Virtual pad designator label layer settings (``PAD_LABELS_TOP``, ``PAD_LABELS_BOTTOM``)."""

    enabled: bool = False
    visibility_mode: VirtualBasicVisibilityMode = "all"
    font_mode: VirtualFontMode | None = None
    stroke_font: VirtualStrokeFont | None = None
    font_family: str | None = None
    font_bold: bool | None = None
    orientation: VirtualPadLabelOrientation = "pad"
    knockout: bool = False
    fill_ratio: float = 0.70
    min_height_mm: float = 0.06
    max_height_mm: float = 2.0
    skip_empty_designators: bool = True
    skip_mechanical_pads: bool = False
    include_through_hole: bool = True
    color_mode: VirtualColorMode = "shaded"
    overrides: dict[str, bool] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class VisibilityOverrideSettings:
    """Per-component visibility override across all 8 component-scoped virtual layer families."""

    assembly_outline: bool | None = None
    assembly_designator: bool | None = None
    pin1: bool | None = None
    pad_labels: bool | None = None
    diodes: bool | None = None
    capacitors: bool | None = None
    inductors: bool | None = None
    resistors: bool | None = None


@dataclass(frozen=True, slots=True)
class VisibilitySettings:
    """Unified component visibility policy across all 8 component-scoped virtual layer families."""

    exclude_kinds: tuple[str, ...] = ("graphical", "net_tie")
    exclude_designator_prefixes: tuple[str, ...] = ()
    outline_parameter: str = "ASSEMBLY_OUTLINE"
    designator_parameter: str = "ASSEMBLY_DESIGNATOR"
    pin1_parameter: str = "PIN1_MARKER"
    pad_labels_parameter: str = "PAD_LABELS"
    diode_parameter: str = "DIODE_SYMBOL"
    capacitor_parameter: str = "CAPACITOR_SYMBOL"
    inductor_parameter: str = "INDUCTOR_SYMBOL"
    resistor_parameter: str = "RESISTOR_SYMBOL"
    overrides: dict[str, VisibilityOverrideSettings] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class VirtualLayerSettings:
    """Shared virtual layer settings for Gerber, IPC-2581, vdoc, SVG, toon, and DR outputs."""

    font_mode: VirtualFontMode = "stroke"
    stroke_font: VirtualStrokeFont = "sans_serif"
    font_family: str = "Arial"
    font_bold: bool = True
    dnp_mode: VirtualDnpMode = "omit"
    parameter_source: VirtualParameterSource = "pcb_then_schematic"
    visibility: VisibilitySettings = field(default_factory=VisibilitySettings)
    cutouts: CutoutSettings = field(default_factory=CutoutSettings)
    pin1: Pin1Settings = field(default_factory=Pin1Settings)
    diodes: DiodeSettings = field(default_factory=DiodeSettings)
    capacitors: CapacitorSettings = field(default_factory=CapacitorSettings)
    inductors: InductorSettings = field(default_factory=InductorSettings)
    resistors: ResistorSettings = field(default_factory=ResistorSettings)
    assembly_outlines: AssemblyOutlineSettings = field(
        default_factory=AssemblyOutlineSettings
    )
    assembly_designators: AssemblyDesignatorSettings = field(
        default_factory=AssemblyDesignatorSettings
    )
    pad_labels: PadLabelSettings = field(default_factory=PadLabelSettings)


def deep_merge_mappings(
    base: Mapping[str, object],
    override: Mapping[str, object],
) -> dict[str, object]:
    """Recursively merge ``override`` on top of ``base`` without mutating inputs."""
    merged: dict[str, object] = dict(base)
    for key, val in override.items():
        existing = merged.get(key)
        if isinstance(existing, Mapping) and isinstance(val, Mapping):
            merged[key] = deep_merge_mappings(
                cast("Mapping[str, object]", existing),
                cast("Mapping[str, object]", val),
            )
        else:
            merged[key] = val
    return merged


def normalize_virtual_layer_raw(
    raw: Mapping[str, object] | None,
) -> dict[str, object]:
    """Normalize a single authored ``virtual_layers`` layer before merging.

    Bridges deprecated ``include_non_polarized`` to ``visibility_mode`` per
    config layer so a higher-precedence layer setting ``include_non_polarized``
    overrides a lower-precedence layer's ``visibility_mode``.
    """
    if not raw:
        return {}
    out: dict[str, object] = {}
    for key, val in raw.items():
        if isinstance(val, Mapping):
            section = dict(cast("Mapping[str, object]", val))
            if key in {"capacitors", "inductors"}:
                if (
                    section.get("visibility_mode") is None
                    and section.get("include_non_polarized") is not None
                ):
                    section["visibility_mode"] = (
                        "all"
                        if bool(section["include_non_polarized"])
                        else "polarized_only"
                    )
                if section.get("visibility_mode") is not None:
                    section.pop("include_non_polarized", None)
            out[key] = section
        else:
            out[key] = val
    return out


def strip_virtual_layer_enabled_flags(
    raw: Mapping[str, object] | None,
) -> dict[str, object]:
    """Strip Gerber-only family ``*.enabled`` toggles when inheriting ``fab.jsonc``
    into view-driven renderers (``pcb-svg``, ``toon``, ``dr``).

    Preserves per-component ``overrides.<REF>.enabled`` untouched.
    """
    if not raw:
        return {}
    out: dict[str, object] = dict(raw)
    for fam in _VIRTUAL_LAYER_FAMILY_KEYS:
        sec = out.get(fam)
        if isinstance(sec, Mapping) and "enabled" in sec:
            copied = dict(cast("Mapping[str, object]", sec))
            copied.pop("enabled", None)
            out[fam] = copied
    return out


def _opt_bool(entry: Mapping[str, object], key: str) -> bool | None:
    val = entry.get(key)
    return bool(val) if val is not None else None


def _opt_str(entry: Mapping[str, object], key: str) -> str | None:
    val = entry.get(key)
    return str(val) if val is not None else None


def _opt_float(entry: Mapping[str, object], key: str) -> float | None:
    val = entry.get(key)
    return float(cast(float, val)) if val is not None else None


def _req_float(entry: Mapping[str, object], key: str, default: float) -> float:
    val = entry.get(key)
    return float(cast(float, val)) if val is not None else default


def _basic_visibility_mode(
    value: object, default: VirtualBasicVisibilityMode = "all"
) -> VirtualBasicVisibilityMode:
    if value is None:
        return default
    tok = str(value).strip().lower()
    if tok == "explicit":
        return "explicit"
    if tok == "all":
        return "all"
    raise ValueError(f"Invalid visibility_mode {value!r}; expected 'all' or 'explicit'")


def _pad_label_orientation(
    value: object, default: VirtualPadLabelOrientation = "pad"
) -> VirtualPadLabelOrientation:
    if value is None:
        return default
    tok = str(value).strip().lower()
    if tok == "pad":
        return "pad"
    if tok == "orthogonal":
        return "orthogonal"
    if tok == "upright":
        return "upright"
    raise ValueError(
        f"Invalid pad_labels.orientation {value!r}; expected 'pad', 'orthogonal', or 'upright'"
    )


def _dnp_mode(value: object, default: VirtualDnpMode = "omit") -> VirtualDnpMode:
    if value is None:
        return default
    tok = str(value).strip().lower()
    if tok == "omit":
        return "omit"
    if tok == "crossout":
        return "crossout"
    raise ValueError(
        f"Invalid virtual_layers.dnp_mode {value!r}; expected 'omit' or 'crossout'"
    )


def _parameter_source(
    value: object,
    default: VirtualParameterSource = "pcb_then_schematic",
) -> VirtualParameterSource:
    if value is None:
        return default
    tok = str(value).strip().lower()
    if tok == "pcb_then_schematic":
        return "pcb_then_schematic"
    if tok == "pcb_only":
        return "pcb_only"
    raise ValueError(
        f"Invalid virtual_layers.parameter_source {value!r}; "
        "expected 'pcb_then_schematic' or 'pcb_only'"
    )


def _polarity_visibility_mode(
    raw_section: Mapping[str, object],
    default: VirtualPolarityVisibilityMode = "polarized_only",
) -> VirtualPolarityVisibilityMode:
    raw_mode = raw_section.get("visibility_mode")
    if raw_mode is not None:
        tok = str(raw_mode).strip().lower()
        if tok == "all":
            return "all"
        if tok == "polarized_only":
            return "polarized_only"
        if tok == "explicit":
            return "explicit"
        raise ValueError(
            f"Invalid visibility_mode {raw_mode!r}; expected 'all', 'polarized_only', or 'explicit'"
        )
    inc = raw_section.get("include_non_polarized")
    if inc is not None:
        return "all" if bool(inc) else "polarized_only"
    return default


def _str_tuple(
    raw: Mapping[str, object], key: str, default: tuple[str, ...]
) -> tuple[str, ...]:
    val = raw.get(key)
    if val is None:
        return default
    return tuple(str(x) for x in cast("list[object]", val))


def _section_mapping(raw: Mapping[str, object], key: str) -> Mapping[str, object]:
    val = raw.get(key)
    return cast("Mapping[str, object]", val) if isinstance(val, Mapping) else {}


def _overrides_mapping(
    section: Mapping[str, object],
) -> Mapping[str, Mapping[str, object]]:
    val = section.get("overrides")
    if not isinstance(val, Mapping):
        return {}
    return {
        str(k): cast("Mapping[str, object]", v)
        for k, v in val.items()
        if isinstance(v, Mapping)
    }


def _bool_overrides_mapping(section: Mapping[str, object]) -> dict[str, bool]:
    val = section.get("overrides")
    if not isinstance(val, Mapping):
        return {}
    return {str(k): bool(v) for k, v in val.items() if v is not None}


def resolve_virtual_layer_settings(
    raw: Mapping[str, object] | None,
    *,
    base_defaults: Mapping[str, object] | None = None,
) -> VirtualLayerSettings:
    """Resolve a raw ``virtual_layers`` mapping into ``VirtualLayerSettings``.

    Optional ``base_defaults`` (for example, ``fab_config`` resolved defaults or
    ``pcb-svg`` visual defaults) is merged underneath normalized ``raw``.
    """
    normalized_raw = normalize_virtual_layer_raw(raw)
    if base_defaults:
        merged = deep_merge_mappings(
            normalize_virtual_layer_raw(base_defaults), normalized_raw
        )
    else:
        merged = normalized_raw

    root_def = VirtualLayerSettings()

    c_def = root_def.cutouts
    c_raw = _section_mapping(merged, "cutouts")
    cutouts = CutoutSettings(
        enabled=bool(c_raw.get("enabled", c_def.enabled))
        if c_raw.get("enabled") is not None
        else c_def.enabled,
        on_profile=bool(c_raw.get("on_profile", c_def.on_profile))
        if c_raw.get("on_profile") is not None
        else c_def.on_profile,
        scope=cast(
            VirtualCutoutScope,
            c_raw["scope"] if c_raw.get("scope") is not None else c_def.scope,
        ),
        hatch=bool(c_raw.get("hatch", c_def.hatch))
        if c_raw.get("hatch") is not None
        else c_def.hatch,
        hatch_angle_deg=_req_float(c_raw, "hatch_angle_deg", c_def.hatch_angle_deg),
        hatch_pitch_mm=_req_float(c_raw, "hatch_pitch_mm", c_def.hatch_pitch_mm),
        label=str(c_raw["label"]) if c_raw.get("label") is not None else c_def.label,
        outline_width_mm=_req_float(c_raw, "outline_width_mm", c_def.outline_width_mm),
        hatch_line_width_mm=_req_float(
            c_raw, "hatch_line_width_mm", c_def.hatch_line_width_mm
        ),
        label_max_font_size_mm=_req_float(
            c_raw, "label_max_font_size_mm", c_def.label_max_font_size_mm
        ),
        label_fill_ratio=_req_float(c_raw, "label_fill_ratio", c_def.label_fill_ratio),
        label_rotation_min_gain=_req_float(
            c_raw, "label_rotation_min_gain", c_def.label_rotation_min_gain
        ),
        color_mode=cast(
            VirtualColorMode,
            c_raw["color_mode"]
            if c_raw.get("color_mode") is not None
            else c_def.color_mode,
        ),
    )

    p_def = root_def.pin1
    p_raw = _section_mapping(merged, "pin1")
    pin1 = Pin1Settings(
        enabled=bool(p_raw["enabled"])
        if p_raw.get("enabled") is not None
        else p_def.enabled,
        visibility_mode=_basic_visibility_mode(
            p_raw.get("visibility_mode"), p_def.visibility_mode
        ),
        pad_parameter=str(p_raw["pad_parameter"])
        if p_raw.get("pad_parameter") is not None
        else p_def.pad_parameter,
        positive_parameter=str(p_raw["positive_parameter"])
        if p_raw.get("positive_parameter") is not None
        else p_def.positive_parameter,
        negative_parameter=str(p_raw["negative_parameter"])
        if p_raw.get("negative_parameter") is not None
        else p_def.negative_parameter,
        exclude_designator_prefixes=_str_tuple(
            p_raw, "exclude_designator_prefixes", p_def.exclude_designator_prefixes
        ),
        exclude_two_pin_prefixes=_str_tuple(
            p_raw, "exclude_two_pin_prefixes", p_def.exclude_two_pin_prefixes
        ),
        diode_ak_labels=bool(p_raw["diode_ak_labels"])
        if p_raw.get("diode_ak_labels") is not None
        else p_def.diode_ak_labels,
        style=cast(
            VirtualPin1Style,
            p_raw["style"] if p_raw.get("style") is not None else p_def.style,
        ),
        knockout=bool(p_raw["knockout"])
        if p_raw.get("knockout") is not None
        else p_def.knockout,
        grid_pad_fill=bool(p_raw["grid_pad_fill"])
        if p_raw.get("grid_pad_fill") is not None
        else p_def.grid_pad_fill,
        dot_diameter_mm=_opt_float(p_raw, "dot_diameter_mm"),
        min_dot_diameter_mm=_req_float(
            p_raw, "min_dot_diameter_mm", p_def.min_dot_diameter_mm
        ),
        max_dot_diameter_mm=_req_float(
            p_raw, "max_dot_diameter_mm", p_def.max_dot_diameter_mm
        ),
        cap_polarity_labels=bool(p_raw["cap_polarity_labels"])
        if p_raw.get("cap_polarity_labels") is not None
        else p_def.cap_polarity_labels,
        inductor_polarity_markers=bool(p_raw["inductor_polarity_markers"])
        if p_raw.get("inductor_polarity_markers") is not None
        else p_def.inductor_polarity_markers,
        label_orientation=cast(
            VirtualPadLabelOrientation,
            p_raw["label_orientation"]
            if p_raw.get("label_orientation") is not None
            else p_def.label_orientation,
        ),
        color_mode=cast(
            VirtualColorMode,
            p_raw["color_mode"]
            if p_raw.get("color_mode") is not None
            else p_def.color_mode,
        ),
        overrides={
            ref: Pin1OverrideSettings(
                enabled=_opt_bool(entry, "enabled"),
                pad=_opt_str(entry, "pad"),
                style=cast(VirtualPin1Style, entry["style"])
                if entry.get("style") is not None
                else None,
                knockout=_opt_bool(entry, "knockout"),
                symbol=_opt_str(entry, "symbol"),
                positive_pad=_opt_str(entry, "positive_pad"),
                negative_pad=_opt_str(entry, "negative_pad"),
            )
            for ref, entry in _overrides_mapping(p_raw).items()
        },
    )

    d_def = root_def.diodes
    d_raw = _section_mapping(merged, "diodes")
    diodes = DiodeSettings(
        enabled=bool(d_raw["enabled"])
        if d_raw.get("enabled") is not None
        else d_def.enabled,
        visibility_mode=_basic_visibility_mode(
            d_raw.get("visibility_mode"), d_def.visibility_mode
        ),
        cathode_parameter=str(d_raw["cathode_parameter"])
        if d_raw.get("cathode_parameter") is not None
        else d_def.cathode_parameter,
        anode_parameter=str(d_raw["anode_parameter"])
        if d_raw.get("anode_parameter") is not None
        else d_def.anode_parameter,
        type_parameter=str(d_raw["type_parameter"])
        if d_raw.get("type_parameter") is not None
        else d_def.type_parameter,
        color_parameter=str(d_raw["color_parameter"])
        if d_raw.get("color_parameter") is not None
        else d_def.color_parameter,
        default_cathode_pad=str(d_raw["default_cathode_pad"])
        if d_raw.get("default_cathode_pad") is not None
        else d_def.default_cathode_pad,
        cathode_pad_names=_str_tuple(
            d_raw, "cathode_pad_names", d_def.cathode_pad_names
        ),
        color_mode=cast(
            VirtualColorMode,
            d_raw["color_mode"]
            if d_raw.get("color_mode") is not None
            else d_def.color_mode,
        ),
        designator_prefixes=_str_tuple(
            d_raw, "designator_prefixes", d_def.designator_prefixes
        ),
        keywords=_str_tuple(d_raw, "keywords", d_def.keywords),
        overrides={
            ref: DiodeOverrideSettings(
                enabled=_opt_bool(entry, "enabled"),
                cathode_pad=_opt_str(entry, "cathode_pad"),
                anode_pad=_opt_str(entry, "anode_pad"),
                diode_type=_opt_str(entry, "diode_type"),
                color=_opt_str(entry, "color"),
            )
            for ref, entry in _overrides_mapping(d_raw).items()
        },
    )

    cap_def = root_def.capacitors
    cap_raw = _section_mapping(merged, "capacitors")
    cap_vis_mode = _polarity_visibility_mode(cap_raw, cap_def.visibility_mode)
    capacitors = CapacitorSettings(
        enabled=bool(cap_raw["enabled"])
        if cap_raw.get("enabled") is not None
        else cap_def.enabled,
        visibility_mode=cap_vis_mode,
        positive_parameter=str(cap_raw["positive_parameter"])
        if cap_raw.get("positive_parameter") is not None
        else cap_def.positive_parameter,
        negative_parameter=str(cap_raw["negative_parameter"])
        if cap_raw.get("negative_parameter") is not None
        else cap_def.negative_parameter,
        type_parameter=str(cap_raw["type_parameter"])
        if cap_raw.get("type_parameter") is not None
        else cap_def.type_parameter,
        color_parameter=str(cap_raw["color_parameter"])
        if cap_raw.get("color_parameter") is not None
        else cap_def.color_parameter,
        default_positive_pad=str(cap_raw["default_positive_pad"])
        if cap_raw.get("default_positive_pad") is not None
        else cap_def.default_positive_pad,
        include_non_polarized=(cap_vis_mode == "all"),
        show_plus_sign=bool(cap_raw["show_plus_sign"])
        if cap_raw.get("show_plus_sign") is not None
        else cap_def.show_plus_sign,
        color_mode=cast(
            VirtualColorMode,
            cap_raw["color_mode"]
            if cap_raw.get("color_mode") is not None
            else cap_def.color_mode,
        ),
        designator_prefixes=_str_tuple(
            cap_raw, "designator_prefixes", cap_def.designator_prefixes
        ),
        keywords=_str_tuple(cap_raw, "keywords", cap_def.keywords),
        overrides={
            ref: CapacitorOverrideSettings(
                enabled=_opt_bool(entry, "enabled"),
                positive_pad=_opt_str(entry, "positive_pad"),
                negative_pad=_opt_str(entry, "negative_pad"),
                polarized=_opt_bool(entry, "polarized"),
                color=_opt_str(entry, "color"),
            )
            for ref, entry in _overrides_mapping(cap_raw).items()
        },
    )

    ind_def = root_def.inductors
    ind_raw = _section_mapping(merged, "inductors")
    ind_vis_mode = _polarity_visibility_mode(ind_raw, ind_def.visibility_mode)
    inductors = InductorSettings(
        enabled=bool(ind_raw["enabled"])
        if ind_raw.get("enabled") is not None
        else ind_def.enabled,
        visibility_mode=ind_vis_mode,
        polarity_parameter=str(ind_raw["polarity_parameter"])
        if ind_raw.get("polarity_parameter") is not None
        else ind_def.polarity_parameter,
        pin1_fallback_parameter=str(ind_raw["pin1_fallback_parameter"])
        if ind_raw.get("pin1_fallback_parameter") is not None
        else ind_def.pin1_fallback_parameter,
        type_parameter=str(ind_raw["type_parameter"])
        if ind_raw.get("type_parameter") is not None
        else ind_def.type_parameter,
        color_parameter=str(ind_raw["color_parameter"])
        if ind_raw.get("color_parameter") is not None
        else ind_def.color_parameter,
        include_non_polarized=(ind_vis_mode == "all"),
        color_mode=cast(
            VirtualColorMode,
            ind_raw["color_mode"]
            if ind_raw.get("color_mode") is not None
            else ind_def.color_mode,
        ),
        designator_prefixes=_str_tuple(
            ind_raw, "designator_prefixes", ind_def.designator_prefixes
        ),
        keywords=_str_tuple(ind_raw, "keywords", ind_def.keywords),
        overrides={
            ref: InductorOverrideSettings(
                enabled=_opt_bool(entry, "enabled"),
                polarity_pad=_opt_str(entry, "polarity_pad"),
                polarized=_opt_bool(entry, "polarized"),
                color=_opt_str(entry, "color"),
            )
            for ref, entry in _overrides_mapping(ind_raw).items()
        },
    )

    res_def = root_def.resistors
    res_raw = _section_mapping(merged, "resistors")
    resistors = ResistorSettings(
        enabled=bool(res_raw["enabled"])
        if res_raw.get("enabled") is not None
        else res_def.enabled,
        visibility_mode=_basic_visibility_mode(
            res_raw.get("visibility_mode"), res_def.visibility_mode
        ),
        style=cast(
            VirtualResistorStyle,
            res_raw["style"] if res_raw.get("style") is not None else res_def.style,
        ),
        style_parameter=str(res_raw["style_parameter"])
        if res_raw.get("style_parameter") is not None
        else res_def.style_parameter,
        color_parameter=str(res_raw["color_parameter"])
        if res_raw.get("color_parameter") is not None
        else res_def.color_parameter,
        color_mode=cast(
            VirtualColorMode,
            res_raw["color_mode"]
            if res_raw.get("color_mode") is not None
            else res_def.color_mode,
        ),
        designator_prefixes=_str_tuple(
            res_raw, "designator_prefixes", res_def.designator_prefixes
        ),
        keywords=_str_tuple(res_raw, "keywords", res_def.keywords),
        overrides={
            ref: ResistorOverrideSettings(
                enabled=_opt_bool(entry, "enabled"),
                style=cast(VirtualResistorStyle, entry["style"])
                if entry.get("style") is not None
                else None,
                color=_opt_str(entry, "color"),
            )
            for ref, entry in _overrides_mapping(res_raw).items()
        },
    )

    ao_def = root_def.assembly_outlines
    ao_raw = _section_mapping(merged, "assembly_outlines")
    assembly_outlines = AssemblyOutlineSettings(
        enabled=bool(ao_raw["enabled"])
        if ao_raw.get("enabled") is not None
        else ao_def.enabled,
        visibility_mode=_basic_visibility_mode(
            ao_raw.get("visibility_mode"), ao_def.visibility_mode
        ),
        detail=cast(
            VirtualAssemblyOutlineDetail,
            ao_raw["detail"] if ao_raw.get("detail") is not None else ao_def.detail,
        ),
        stroke_width_mm=_req_float(ao_raw, "stroke_width_mm", ao_def.stroke_width_mm),
        detail_stroke_width_mm=_req_float(
            ao_raw, "detail_stroke_width_mm", ao_def.detail_stroke_width_mm
        ),
        dnp_crossout_stroke_width_mm=_opt_float(ao_raw, "dnp_crossout_stroke_width_mm"),
        overrides={
            ref: AssemblyOutlineOverrideSettings(
                enabled=_opt_bool(entry, "enabled"),
                detail=cast(VirtualAssemblyOutlineDetail, entry["detail"])
                if entry.get("detail") is not None
                else None,
            )
            for ref, entry in _overrides_mapping(ao_raw).items()
        },
    )

    ad_def = root_def.assembly_designators
    ad_raw = _section_mapping(merged, "assembly_designators")
    assembly_designators = AssemblyDesignatorSettings(
        enabled=bool(ad_raw["enabled"])
        if ad_raw.get("enabled") is not None
        else ad_def.enabled,
        visibility_mode=_basic_visibility_mode(
            ad_raw.get("visibility_mode"), ad_def.visibility_mode
        ),
        min_font_size_mm=_req_float(
            ad_raw, "min_font_size_mm", ad_def.min_font_size_mm
        ),
        max_font_size_mm=_req_float(
            ad_raw, "max_font_size_mm", ad_def.max_font_size_mm
        ),
        fill_ratio=_req_float(ad_raw, "fill_ratio", ad_def.fill_ratio),
        oblique_min_aspect_ratio=_req_float(
            ad_raw, "oblique_min_aspect_ratio", ad_def.oblique_min_aspect_ratio
        ),
        overrides=_bool_overrides_mapping(ad_raw),
    )

    pl_def = root_def.pad_labels
    pl_raw = _section_mapping(merged, "pad_labels")
    pad_labels = PadLabelSettings(
        enabled=bool(pl_raw["enabled"])
        if pl_raw.get("enabled") is not None
        else pl_def.enabled,
        visibility_mode=_basic_visibility_mode(
            pl_raw.get("visibility_mode"), pl_def.visibility_mode
        ),
        font_mode=(
            cast(VirtualFontMode, pl_raw["font_mode"])
            if pl_raw.get("font_mode") is not None
            else None
        ),
        stroke_font=(
            cast(VirtualStrokeFont, pl_raw["stroke_font"])
            if pl_raw.get("stroke_font") is not None
            else None
        ),
        font_family=_opt_str(pl_raw, "font_family"),
        font_bold=_opt_bool(pl_raw, "font_bold"),
        orientation=_pad_label_orientation(
            pl_raw.get("orientation"), pl_def.orientation
        ),
        knockout=bool(pl_raw["knockout"])
        if pl_raw.get("knockout") is not None
        else pl_def.knockout,
        fill_ratio=_req_float(pl_raw, "fill_ratio", pl_def.fill_ratio),
        min_height_mm=_req_float(pl_raw, "min_height_mm", pl_def.min_height_mm),
        max_height_mm=_req_float(pl_raw, "max_height_mm", pl_def.max_height_mm),
        skip_empty_designators=bool(pl_raw["skip_empty_designators"])
        if pl_raw.get("skip_empty_designators") is not None
        else pl_def.skip_empty_designators,
        skip_mechanical_pads=bool(pl_raw["skip_mechanical_pads"])
        if pl_raw.get("skip_mechanical_pads") is not None
        else pl_def.skip_mechanical_pads,
        include_through_hole=bool(pl_raw["include_through_hole"])
        if pl_raw.get("include_through_hole") is not None
        else pl_def.include_through_hole,
        color_mode=cast(
            VirtualColorMode,
            pl_raw["color_mode"]
            if pl_raw.get("color_mode") is not None
            else pl_def.color_mode,
        ),
        overrides=_bool_overrides_mapping(pl_raw),
    )

    vis_def = root_def.visibility
    vis_raw = _section_mapping(merged, "visibility")
    visibility = VisibilitySettings(
        exclude_kinds=_str_tuple(vis_raw, "exclude_kinds", vis_def.exclude_kinds),
        exclude_designator_prefixes=_str_tuple(
            vis_raw, "exclude_designator_prefixes", vis_def.exclude_designator_prefixes
        ),
        outline_parameter=str(vis_raw["outline_parameter"])
        if vis_raw.get("outline_parameter") is not None
        else vis_def.outline_parameter,
        designator_parameter=str(vis_raw["designator_parameter"])
        if vis_raw.get("designator_parameter") is not None
        else vis_def.designator_parameter,
        pin1_parameter=str(vis_raw["pin1_parameter"])
        if vis_raw.get("pin1_parameter") is not None
        else vis_def.pin1_parameter,
        pad_labels_parameter=str(vis_raw["pad_labels_parameter"])
        if vis_raw.get("pad_labels_parameter") is not None
        else vis_def.pad_labels_parameter,
        diode_parameter=str(vis_raw["diode_parameter"])
        if vis_raw.get("diode_parameter") is not None
        else vis_def.diode_parameter,
        capacitor_parameter=str(vis_raw["capacitor_parameter"])
        if vis_raw.get("capacitor_parameter") is not None
        else vis_def.capacitor_parameter,
        inductor_parameter=str(vis_raw["inductor_parameter"])
        if vis_raw.get("inductor_parameter") is not None
        else vis_def.inductor_parameter,
        resistor_parameter=str(vis_raw["resistor_parameter"])
        if vis_raw.get("resistor_parameter") is not None
        else vis_def.resistor_parameter,
        overrides={
            ref: VisibilityOverrideSettings(
                assembly_outline=_opt_bool(entry, "assembly_outline"),
                assembly_designator=_opt_bool(entry, "assembly_designator"),
                pin1=_opt_bool(entry, "pin1"),
                pad_labels=_opt_bool(entry, "pad_labels"),
                diodes=_opt_bool(entry, "diodes"),
                capacitors=_opt_bool(entry, "capacitors"),
                inductors=_opt_bool(entry, "inductors"),
                resistors=_opt_bool(entry, "resistors"),
            )
            for ref, entry in _overrides_mapping(vis_raw).items()
        },
    )

    return VirtualLayerSettings(
        font_mode=cast(
            VirtualFontMode,
            merged["font_mode"]
            if merged.get("font_mode") is not None
            else root_def.font_mode,
        ),
        stroke_font=cast(
            VirtualStrokeFont,
            merged["stroke_font"]
            if merged.get("stroke_font") is not None
            else root_def.stroke_font,
        ),
        font_family=str(merged["font_family"])
        if merged.get("font_family") is not None
        else root_def.font_family,
        font_bold=bool(merged["font_bold"])
        if merged.get("font_bold") is not None
        else root_def.font_bold,
        dnp_mode=_dnp_mode(merged.get("dnp_mode"), root_def.dnp_mode),
        parameter_source=_parameter_source(
            merged.get("parameter_source"), root_def.parameter_source
        ),
        visibility=visibility,
        cutouts=cutouts,
        pin1=pin1,
        diodes=diodes,
        capacitors=capacitors,
        inductors=inductors,
        resistors=resistors,
        assembly_outlines=assembly_outlines,
        assembly_designators=assembly_designators,
        pad_labels=pad_labels,
    )


def build_virtual_layer_options(
    settings: VirtualLayerSettings,
    *,
    excluded_designators: frozenset[str] = frozenset(),
    hlr_cache: AssemblyHlrCache | None = None,
    progress: GeometerProgressCallback | None = None,
) -> VirtualLayerOptions:
    """Map resolved ``VirtualLayerSettings`` into ``altium_monkey.fab.virtual.VirtualLayerOptions``."""
    from altium_monkey.fab.virtual import (
        AssemblyDesignatorLayerOptions,
        AssemblyOutlineLayerOptions,
        AssemblyOutlineOverride,
        CapacitorLayerOptions,
        CapacitorOverride,
        ComponentVisibilityOverride,
        ComponentVisibilityPolicy,
        CutoutLayerOptions,
        DiodeLayerOptions,
        DiodeOverride,
        InductorLayerOptions,
        InductorOverride,
        PadLabelLayerOptions,
        Pin1LayerOptions,
        Pin1Override,
        ResistorLayerOptions,
        ResistorOverride,
        VirtualLayerOptions,
    )

    vis = settings.visibility
    pl = settings.pad_labels
    return VirtualLayerOptions(
        font_mode=settings.font_mode,
        stroke_font=settings.stroke_font,
        font_family=settings.font_family,
        font_bold=settings.font_bold,
        dnp_mode=settings.dnp_mode,
        parameter_source=settings.parameter_source,
        visibility=ComponentVisibilityPolicy(
            exclude_kinds=vis.exclude_kinds,
            exclude_designator_prefixes=vis.exclude_designator_prefixes,
            outline_parameter=vis.outline_parameter,
            designator_parameter=vis.designator_parameter,
            pin1_parameter=vis.pin1_parameter,
            pad_labels_parameter=vis.pad_labels_parameter,
            diode_parameter=vis.diode_parameter,
            capacitor_parameter=vis.capacitor_parameter,
            inductor_parameter=vis.inductor_parameter,
            resistor_parameter=vis.resistor_parameter,
            overrides={
                ref: ComponentVisibilityOverride(
                    assembly_outline=entry.assembly_outline,
                    assembly_designator=entry.assembly_designator,
                    pin1=entry.pin1,
                    pad_labels=entry.pad_labels,
                    diodes=entry.diodes,
                    capacitors=entry.capacitors,
                    inductors=entry.inductors,
                    resistors=entry.resistors,
                )
                for ref, entry in vis.overrides.items()
            },
            excluded_designators=excluded_designators,
        ),
        cutouts=CutoutLayerOptions(
            scope=settings.cutouts.scope,
            hatch=settings.cutouts.hatch,
            hatch_angle_deg=settings.cutouts.hatch_angle_deg,
            hatch_pitch_mm=settings.cutouts.hatch_pitch_mm,
            label=settings.cutouts.label,
            on_profile=settings.cutouts.on_profile,
            outline_width_mm=settings.cutouts.outline_width_mm,
            hatch_line_width_mm=settings.cutouts.hatch_line_width_mm,
            label_max_font_size_mm=settings.cutouts.label_max_font_size_mm,
            label_fill_ratio=settings.cutouts.label_fill_ratio,
            label_rotation_min_gain=settings.cutouts.label_rotation_min_gain,
            color_mode=settings.cutouts.color_mode,
        ),
        pin1=Pin1LayerOptions(
            visibility_mode=settings.pin1.visibility_mode,
            pad_parameter=settings.pin1.pad_parameter,
            positive_parameter=settings.pin1.positive_parameter,
            negative_parameter=settings.pin1.negative_parameter,
            exclude_designator_prefixes=settings.pin1.exclude_designator_prefixes,
            exclude_two_pin_prefixes=settings.pin1.exclude_two_pin_prefixes,
            diode_ak_labels=settings.pin1.diode_ak_labels,
            style=settings.pin1.style,
            knockout=settings.pin1.knockout,
            grid_pad_fill=settings.pin1.grid_pad_fill,
            dot_diameter_mm=settings.pin1.dot_diameter_mm,
            min_dot_diameter_mm=settings.pin1.min_dot_diameter_mm,
            max_dot_diameter_mm=settings.pin1.max_dot_diameter_mm,
            cap_polarity_labels=settings.pin1.cap_polarity_labels,
            inductor_polarity_markers=settings.pin1.inductor_polarity_markers,
            label_orientation=settings.pin1.label_orientation,
            color_mode=settings.pin1.color_mode,
            overrides={
                ref: Pin1Override(
                    enabled=entry.enabled,
                    pad=entry.pad,
                    style=entry.style,
                    knockout=entry.knockout,
                    symbol=entry.symbol,
                    positive_pad=entry.positive_pad,
                    negative_pad=entry.negative_pad,
                )
                for ref, entry in settings.pin1.overrides.items()
            },
        ),
        diodes=DiodeLayerOptions(
            visibility_mode=settings.diodes.visibility_mode,
            cathode_parameter=settings.diodes.cathode_parameter,
            anode_parameter=settings.diodes.anode_parameter,
            type_parameter=settings.diodes.type_parameter,
            color_parameter=settings.diodes.color_parameter,
            default_cathode_pad=settings.diodes.default_cathode_pad,
            cathode_pad_names=settings.diodes.cathode_pad_names,
            color_mode=settings.diodes.color_mode,
            designator_prefixes=settings.diodes.designator_prefixes,
            keywords=settings.diodes.keywords,
            overrides={
                ref: DiodeOverride(
                    enabled=entry.enabled,
                    cathode_pad=entry.cathode_pad,
                    anode_pad=entry.anode_pad,
                    diode_type=entry.diode_type,
                    color=entry.color,
                )
                for ref, entry in settings.diodes.overrides.items()
            },
        ),
        capacitors=CapacitorLayerOptions(
            visibility_mode=settings.capacitors.effective_visibility_mode,
            positive_parameter=settings.capacitors.positive_parameter,
            negative_parameter=settings.capacitors.negative_parameter,
            type_parameter=settings.capacitors.type_parameter,
            color_parameter=settings.capacitors.color_parameter,
            default_positive_pad=settings.capacitors.default_positive_pad,
            include_non_polarized=(
                settings.capacitors.effective_visibility_mode == "all"
            ),
            show_plus_sign=settings.capacitors.show_plus_sign,
            color_mode=settings.capacitors.color_mode,
            designator_prefixes=settings.capacitors.designator_prefixes,
            keywords=settings.capacitors.keywords,
            overrides={
                ref: CapacitorOverride(
                    enabled=entry.enabled,
                    positive_pad=entry.positive_pad,
                    negative_pad=entry.negative_pad,
                    polarized=entry.polarized,
                    color=entry.color,
                )
                for ref, entry in settings.capacitors.overrides.items()
            },
        ),
        inductors=InductorLayerOptions(
            visibility_mode=settings.inductors.effective_visibility_mode,
            polarity_parameter=settings.inductors.polarity_parameter,
            pin1_fallback_parameter=settings.inductors.pin1_fallback_parameter,
            type_parameter=settings.inductors.type_parameter,
            color_parameter=settings.inductors.color_parameter,
            include_non_polarized=(
                settings.inductors.effective_visibility_mode == "all"
            ),
            color_mode=settings.inductors.color_mode,
            designator_prefixes=settings.inductors.designator_prefixes,
            keywords=settings.inductors.keywords,
            overrides={
                ref: InductorOverride(
                    enabled=entry.enabled,
                    polarity_pad=entry.polarity_pad,
                    polarized=entry.polarized,
                    color=entry.color,
                )
                for ref, entry in settings.inductors.overrides.items()
            },
        ),
        resistors=ResistorLayerOptions(
            visibility_mode=settings.resistors.visibility_mode,
            style=settings.resistors.style,
            style_parameter=settings.resistors.style_parameter,
            color_parameter=settings.resistors.color_parameter,
            color_mode=settings.resistors.color_mode,
            designator_prefixes=settings.resistors.designator_prefixes,
            keywords=settings.resistors.keywords,
            overrides={
                ref: ResistorOverride(
                    enabled=entry.enabled,
                    style=entry.style,
                    color=entry.color,
                )
                for ref, entry in settings.resistors.overrides.items()
            },
        ),
        assembly_outlines=AssemblyOutlineLayerOptions(
            visibility_mode=settings.assembly_outlines.visibility_mode,
            detail=settings.assembly_outlines.detail,
            stroke_width_mm=settings.assembly_outlines.stroke_width_mm,
            detail_stroke_width_mm=settings.assembly_outlines.detail_stroke_width_mm,
            dnp_crossout_stroke_width_mm=(
                settings.assembly_outlines.dnp_crossout_stroke_width_mm
            ),
            overrides={
                ref: AssemblyOutlineOverride(
                    enabled=entry.enabled,
                    detail=entry.detail,
                )
                for ref, entry in settings.assembly_outlines.overrides.items()
            },
        ),
        assembly_designators=AssemblyDesignatorLayerOptions(
            visibility_mode=settings.assembly_designators.visibility_mode,
            min_font_size_mm=settings.assembly_designators.min_font_size_mm,
            max_font_size_mm=settings.assembly_designators.max_font_size_mm,
            fill_ratio=settings.assembly_designators.fill_ratio,
            oblique_min_aspect_ratio=settings.assembly_designators.oblique_min_aspect_ratio,
            overrides=dict(settings.assembly_designators.overrides),
        ),
        pad_labels=PadLabelLayerOptions(
            visibility_mode=pl.visibility_mode,
            font_mode=pl.font_mode if pl.font_mode is not None else settings.font_mode,
            stroke_font=(
                pl.stroke_font if pl.stroke_font is not None else settings.stroke_font
            ),
            font_family=(
                pl.font_family if pl.font_family is not None else settings.font_family
            ),
            font_bold=(
                pl.font_bold if pl.font_bold is not None else settings.font_bold
            ),
            orientation=pl.orientation,
            knockout=pl.knockout,
            fill_ratio=pl.fill_ratio,
            min_height_nm=pl.min_height_mm * 1_000_000.0,
            max_height_nm=pl.max_height_mm * 1_000_000.0,
            skip_empty_designators=pl.skip_empty_designators,
            skip_mechanical_pads=pl.skip_mechanical_pads,
            include_through_hole=pl.include_through_hole,
            color_mode=pl.color_mode,
            overrides=dict(pl.overrides),
        ),
        hlr_cache=hlr_cache,
        progress=progress,
    )


def virtual_settings_to_raw_dict(settings: VirtualLayerSettings) -> dict[str, object]:
    """Serialize resolved ``VirtualLayerSettings`` to the canonical ``VirtualLayersConfig``
    dict shape, omitting ``None`` optional fields so sealed MCO schemas validate cleanly."""
    vis = settings.visibility
    pin1 = settings.pin1
    diodes = settings.diodes
    caps = settings.capacitors
    inds = settings.inductors
    res = settings.resistors
    outlines = settings.assembly_outlines
    desigs = settings.assembly_designators
    pad_labels = settings.pad_labels

    pin1_dict: dict[str, object] = {
        "enabled": pin1.enabled,
        "visibility_mode": pin1.visibility_mode,
        "pad_parameter": pin1.pad_parameter,
        "positive_parameter": pin1.positive_parameter,
        "negative_parameter": pin1.negative_parameter,
        "exclude_designator_prefixes": list(pin1.exclude_designator_prefixes),
        "exclude_two_pin_prefixes": list(pin1.exclude_two_pin_prefixes),
        "diode_ak_labels": pin1.diode_ak_labels,
        "style": pin1.style,
        "knockout": pin1.knockout,
        "grid_pad_fill": pin1.grid_pad_fill,
        "min_dot_diameter_mm": pin1.min_dot_diameter_mm,
        "max_dot_diameter_mm": pin1.max_dot_diameter_mm,
        "cap_polarity_labels": pin1.cap_polarity_labels,
        "inductor_polarity_markers": pin1.inductor_polarity_markers,
        "label_orientation": pin1.label_orientation,
        "color_mode": pin1.color_mode,
    }
    if pin1.dot_diameter_mm is not None:
        pin1_dict["dot_diameter_mm"] = pin1.dot_diameter_mm
    if pin1.overrides:
        pin1_dict["overrides"] = {
            k: {
                **({"enabled": v.enabled} if v.enabled is not None else {}),
                **({"pad": v.pad} if v.pad is not None else {}),
                **({"style": v.style} if v.style is not None else {}),
                **({"knockout": v.knockout} if v.knockout is not None else {}),
                **({"symbol": v.symbol} if v.symbol is not None else {}),
                **(
                    {"positive_pad": v.positive_pad}
                    if v.positive_pad is not None
                    else {}
                ),
                **(
                    {"negative_pad": v.negative_pad}
                    if v.negative_pad is not None
                    else {}
                ),
            }
            for k, v in pin1.overrides.items()
        }

    pad_labels_dict: dict[str, object] = {
        "enabled": pad_labels.enabled,
        "visibility_mode": pad_labels.visibility_mode,
        "orientation": pad_labels.orientation,
        "knockout": pad_labels.knockout,
        "fill_ratio": pad_labels.fill_ratio,
        "min_height_mm": pad_labels.min_height_mm,
        "max_height_mm": pad_labels.max_height_mm,
        "skip_empty_designators": pad_labels.skip_empty_designators,
        "skip_mechanical_pads": pad_labels.skip_mechanical_pads,
        "include_through_hole": pad_labels.include_through_hole,
        "color_mode": pad_labels.color_mode,
    }
    if pad_labels.font_mode is not None:
        pad_labels_dict["font_mode"] = pad_labels.font_mode
    if pad_labels.stroke_font is not None:
        pad_labels_dict["stroke_font"] = pad_labels.stroke_font
    if pad_labels.font_family is not None:
        pad_labels_dict["font_family"] = pad_labels.font_family
    if pad_labels.font_bold is not None:
        pad_labels_dict["font_bold"] = pad_labels.font_bold
    if pad_labels.overrides:
        pad_labels_dict["overrides"] = dict(pad_labels.overrides)

    vis_overrides: dict[str, object] = {}
    for key, ov in vis.overrides.items():
        entry: dict[str, object] = {}
        if ov.assembly_outline is not None:
            entry["assembly_outline"] = ov.assembly_outline
        if ov.assembly_designator is not None:
            entry["assembly_designator"] = ov.assembly_designator
        if ov.pin1 is not None:
            entry["pin1"] = ov.pin1
        if ov.pad_labels is not None:
            entry["pad_labels"] = ov.pad_labels
        if ov.diodes is not None:
            entry["diodes"] = ov.diodes
        if ov.capacitors is not None:
            entry["capacitors"] = ov.capacitors
        if ov.inductors is not None:
            entry["inductors"] = ov.inductors
        if ov.resistors is not None:
            entry["resistors"] = ov.resistors
        if entry:
            vis_overrides[key] = entry

    return {
        "font_mode": settings.font_mode,
        "stroke_font": settings.stroke_font,
        "font_family": settings.font_family,
        "font_bold": settings.font_bold,
        "dnp_mode": settings.dnp_mode,
        "parameter_source": settings.parameter_source,
        "visibility": {
            "exclude_kinds": list(vis.exclude_kinds),
            "exclude_designator_prefixes": list(vis.exclude_designator_prefixes),
            "outline_parameter": vis.outline_parameter,
            "designator_parameter": vis.designator_parameter,
            "pin1_parameter": vis.pin1_parameter,
            "pad_labels_parameter": vis.pad_labels_parameter,
            "diode_parameter": vis.diode_parameter,
            "capacitor_parameter": vis.capacitor_parameter,
            "inductor_parameter": vis.inductor_parameter,
            "resistor_parameter": vis.resistor_parameter,
            **({"overrides": vis_overrides} if vis_overrides else {}),
        },
        "cutouts": {
            "enabled": settings.cutouts.enabled,
            "on_profile": settings.cutouts.on_profile,
            "scope": settings.cutouts.scope,
            "hatch": settings.cutouts.hatch,
            "hatch_angle_deg": settings.cutouts.hatch_angle_deg,
            "hatch_pitch_mm": settings.cutouts.hatch_pitch_mm,
            "label": settings.cutouts.label,
            "outline_width_mm": settings.cutouts.outline_width_mm,
            "hatch_line_width_mm": settings.cutouts.hatch_line_width_mm,
            "label_max_font_size_mm": settings.cutouts.label_max_font_size_mm,
            "label_fill_ratio": settings.cutouts.label_fill_ratio,
            "label_rotation_min_gain": settings.cutouts.label_rotation_min_gain,
            "color_mode": settings.cutouts.color_mode,
        },
        "pin1": pin1_dict,
        "diodes": {
            "enabled": diodes.enabled,
            "visibility_mode": diodes.visibility_mode,
            "cathode_parameter": diodes.cathode_parameter,
            "anode_parameter": diodes.anode_parameter,
            "type_parameter": diodes.type_parameter,
            "color_parameter": diodes.color_parameter,
            "default_cathode_pad": diodes.default_cathode_pad,
            "cathode_pad_names": list(diodes.cathode_pad_names),
            "color_mode": diodes.color_mode,
            "designator_prefixes": list(diodes.designator_prefixes),
            "keywords": list(diodes.keywords),
            **(
                {
                    "overrides": {
                        k: {
                            **({"enabled": v.enabled} if v.enabled is not None else {}),
                            **(
                                {"cathode_pad": v.cathode_pad}
                                if v.cathode_pad is not None
                                else {}
                            ),
                            **(
                                {"anode_pad": v.anode_pad}
                                if v.anode_pad is not None
                                else {}
                            ),
                            **(
                                {"diode_type": v.diode_type}
                                if v.diode_type is not None
                                else {}
                            ),
                            **({"color": v.color} if v.color is not None else {}),
                        }
                        for k, v in diodes.overrides.items()
                    }
                }
                if diodes.overrides
                else {}
            ),
        },
        "capacitors": {
            "enabled": caps.enabled,
            "visibility_mode": caps.effective_visibility_mode,
            "positive_parameter": caps.positive_parameter,
            "negative_parameter": caps.negative_parameter,
            "type_parameter": caps.type_parameter,
            "color_parameter": caps.color_parameter,
            "default_positive_pad": caps.default_positive_pad,
            "show_plus_sign": caps.show_plus_sign,
            "color_mode": caps.color_mode,
            "designator_prefixes": list(caps.designator_prefixes),
            "keywords": list(caps.keywords),
            **(
                {
                    "overrides": {
                        k: {
                            **({"enabled": v.enabled} if v.enabled is not None else {}),
                            **(
                                {"positive_pad": v.positive_pad}
                                if v.positive_pad is not None
                                else {}
                            ),
                            **(
                                {"negative_pad": v.negative_pad}
                                if v.negative_pad is not None
                                else {}
                            ),
                            **(
                                {"polarized": v.polarized}
                                if v.polarized is not None
                                else {}
                            ),
                            **({"color": v.color} if v.color is not None else {}),
                        }
                        for k, v in caps.overrides.items()
                    }
                }
                if caps.overrides
                else {}
            ),
        },
        "inductors": {
            "enabled": inds.enabled,
            "visibility_mode": inds.effective_visibility_mode,
            "polarity_parameter": inds.polarity_parameter,
            "pin1_fallback_parameter": inds.pin1_fallback_parameter,
            "type_parameter": inds.type_parameter,
            "color_parameter": inds.color_parameter,
            "color_mode": inds.color_mode,
            "designator_prefixes": list(inds.designator_prefixes),
            "keywords": list(inds.keywords),
            **(
                {
                    "overrides": {
                        k: {
                            **({"enabled": v.enabled} if v.enabled is not None else {}),
                            **(
                                {"polarity_pad": v.polarity_pad}
                                if v.polarity_pad is not None
                                else {}
                            ),
                            **(
                                {"polarized": v.polarized}
                                if v.polarized is not None
                                else {}
                            ),
                            **({"color": v.color} if v.color is not None else {}),
                        }
                        for k, v in inds.overrides.items()
                    }
                }
                if inds.overrides
                else {}
            ),
        },
        "resistors": {
            "enabled": res.enabled,
            "visibility_mode": res.visibility_mode,
            "style": res.style,
            "style_parameter": res.style_parameter,
            "color_parameter": res.color_parameter,
            "color_mode": res.color_mode,
            "designator_prefixes": list(res.designator_prefixes),
            "keywords": list(res.keywords),
            **(
                {
                    "overrides": {
                        k: {
                            **({"enabled": v.enabled} if v.enabled is not None else {}),
                            **({"style": v.style} if v.style is not None else {}),
                            **({"color": v.color} if v.color is not None else {}),
                        }
                        for k, v in res.overrides.items()
                    }
                }
                if res.overrides
                else {}
            ),
        },
        "assembly_outlines": {
            "enabled": outlines.enabled,
            "visibility_mode": outlines.visibility_mode,
            "detail": outlines.detail,
            "stroke_width_mm": outlines.stroke_width_mm,
            "detail_stroke_width_mm": outlines.detail_stroke_width_mm,
            **(
                {"dnp_crossout_stroke_width_mm": outlines.dnp_crossout_stroke_width_mm}
                if outlines.dnp_crossout_stroke_width_mm is not None
                else {}
            ),
            **(
                {
                    "overrides": {
                        k: {
                            **({"enabled": v.enabled} if v.enabled is not None else {}),
                            **({"detail": v.detail} if v.detail is not None else {}),
                        }
                        for k, v in outlines.overrides.items()
                    }
                }
                if outlines.overrides
                else {}
            ),
        },
        "assembly_designators": {
            "enabled": desigs.enabled,
            "visibility_mode": desigs.visibility_mode,
            "min_font_size_mm": desigs.min_font_size_mm,
            "max_font_size_mm": desigs.max_font_size_mm,
            "fill_ratio": desigs.fill_ratio,
            "oblique_min_aspect_ratio": desigs.oblique_min_aspect_ratio,
            **({"overrides": dict(desigs.overrides)} if desigs.overrides else {}),
        },
        "pad_labels": pad_labels_dict,
    }


def load_sibling_fab_virtual_layers(
    input_path: Path,
) -> tuple[dict[str, object] | None, Path | None]:
    """Read raw ``virtual_layers`` from a sibling ``fab.jsonc`` if present (read-only).

    Never creates or mutates ``fab.jsonc``. Validates via ``load_fab_config`` so
    malformed sibling configs surface actionable errors.
    """
    from altium_cruncher.altium_cruncher_fab_config import (
        FAB_CONFIG_FILENAME,
        load_fab_config,
    )

    folder = input_path if input_path.is_dir() else input_path.parent
    sibling = folder / FAB_CONFIG_FILENAME
    if not sibling.is_file():
        return None, None
    authored = load_fab_config(sibling)
    raw_vl = authored.get("virtual_layers")
    if not isinstance(raw_vl, Mapping) or not raw_vl:
        return None, None
    return dict(cast("Mapping[str, object]", raw_vl)), sibling


__all__ = [
    "AssemblyDesignatorSettings",
    "AssemblyOutlineOverrideSettings",
    "AssemblyOutlineSettings",
    "CapacitorOverrideSettings",
    "CapacitorSettings",
    "CutoutSettings",
    "DiodeOverrideSettings",
    "DiodeSettings",
    "InductorOverrideSettings",
    "InductorSettings",
    "PadLabelSettings",
    "Pin1OverrideSettings",
    "Pin1Settings",
    "ResistorOverrideSettings",
    "ResistorSettings",
    "VirtualAssemblyOutlineDetail",
    "VirtualBasicVisibilityMode",
    "VirtualColorMode",
    "VirtualCutoutScope",
    "VirtualDnpMode",
    "VirtualFontMode",
    "VirtualLayerSettings",
    "VirtualPin1Style",
    "VirtualPolarityVisibilityMode",
    "VirtualResistorStyle",
    "VirtualStrokeFont",
    "VisibilityOverrideSettings",
    "VisibilitySettings",
    "build_virtual_layer_options",
    "deep_merge_mappings",
    "load_sibling_fab_virtual_layers",
    "normalize_virtual_layer_raw",
    "resolve_virtual_layer_settings",
    "strip_virtual_layer_enabled_flags",
    "virtual_settings_to_raw_dict",
]
