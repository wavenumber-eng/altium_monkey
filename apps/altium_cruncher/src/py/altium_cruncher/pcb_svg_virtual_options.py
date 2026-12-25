"""Shared adapter mapping ``PcbSvgConfig`` + sibling ``fab.jsonc`` + view styles +
exclusions to ``altium_monkey.fab.virtual.VirtualLayerOptions`` and
``VirtualItemStyle`` overrides.

Layering order (lowest -> highest):
1. ``_PCB_SVG_VIRTUAL_DEFAULTS`` (preserves monochrome Pin 1, 0.25/0.55 dot sizing,
   and 2.0 mm cutout hatch pitch)
2. Sibling ``fab.jsonc`` raw ``virtual_layers`` (Gerber-only family ``*.enabled``
   toggles stripped; normalized per layer)
3. Authored legacy ``pcb.svg.config`` sections (``assembly``, ``pin1``, ``diodes``,
   ``capacitors``, ``inductors``, ``resistors``, ``pad_labels``, ``components``)
4. Authored ``pcb.svg.config`` ``virtual_layers`` section (normalized per layer)
5. Active view ``styles`` and ``assembly_hlr_mode``
6. Gate 1 DNP / variant ``excluded_designators`` (always wins)
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal, cast

from altium_monkey.fab.virtual import (
    AssemblyHlrCache,
    AssemblyOutlineDetail,
    HlrProjectedArc,
    HlrProjectedGeometry,
    VirtualColorMode,
    VirtualItemStyle,
    VirtualLayerOptions,
    canonical_virtual_layer_key,
)

from .altium_cruncher_pcb_svg_config import (
    PcbSvgAssemblyConfig,
    PcbSvgCapacitorConfig,
    PcbSvgConfig,
    PcbSvgDiodeConfig,
    PcbSvgInductorConfig,
    PcbSvgPadLabelConfig,
    PcbSvgPin1Config,
    PcbSvgResistorConfig,
    PcbSvgViewConfig,
    default_pcb_svg_styles,
)
from .pcb_svg_helpers import style_bool, style_color, style_float
from .virtual_layers_config import (
    VirtualLayerSettings,
    build_virtual_layer_options,
    deep_merge_mappings,
    normalize_virtual_layer_raw,
    resolve_virtual_layer_settings,
    strip_virtual_layer_enabled_flags,
)

if TYPE_CHECKING:
    from .pcb_svg_model_cache import PcbSvgModelCache


_MM_TO_NM = 1_000_000.0
_DEFAULT_DIODE_TERMS_LOWER = frozenset({"diode", "schottky", "zener", "tvs", "led"})

_PCB_SVG_VIRTUAL_DEFAULTS: dict[str, object] = {
    "font_mode": "truetype",
    "font_family": "Arial",
    "font_bold": True,
    "cutouts": {
        "hatch_pitch_mm": 2.0,
    },
    "pin1": {
        "min_dot_diameter_mm": 0.25,
        "max_dot_diameter_mm": 0.55,
        "color_mode": "monochrome",
    },
}


class PcbSvgAssemblyHlrCache:
    """Adapter exposing ``PcbSvgModelCache`` as ``AssemblyHlrCache``.

    Uses the exact same disk-cache key format as ``acr fab`` and
    ``pcb_svg_overlay_hlr`` so cached STEP projections are reused across
    ``fab``, ``pcb-svg``, and ``dr``.
    """

    def __init__(self, model_cache: PcbSvgModelCache) -> None:
        self._model_cache = model_cache

    @staticmethod
    def _disk_key(
        model_hash: str,
        side: str,
        pose_signature: tuple[float, ...],
    ) -> str:
        from .altium_cruncher_pcb_svg_assembly_projection import (
            AssemblyProjectionCache,
            AssemblyProjectionOptions,
            _disk_key,
        )

        opts = AssemblyProjectionOptions(
            side="bottom" if side == "bottom" else "top",
            include_visible=True,
            include_outline=True,
            round_digits=4,
            outline_algorithm="fast-mesh-shadow",
            fast={
                "include_hidden": False,
                "include_boundaries": True,
                "include_creases": True,
                "include_silhouettes": True,
                "suppress_coplanar_seams": True,
            },
            line_mode="arcs",
            arc_tolerance_mm=0.005,
        )
        key = AssemblyProjectionCache.build_cache_key(
            model_hash=model_hash,
            pose_signature=pose_signature,
            options=opts,
        )
        return _disk_key(key)

    def load(
        self,
        model_hash: str,
        side: Literal["top", "bottom"],
        pose_signature: tuple[float, ...],
    ) -> HlrProjectedGeometry | None:
        from .altium_cruncher_pcb_svg_assembly_projection import (
            _CACHE_KIND,
            _decode_geometry,
        )

        disk_key = self._disk_key(model_hash, side, pose_signature)
        cached = self._model_cache.load(_CACHE_KIND, disk_key, _decode_geometry)
        if cached is None:
            return None
        return HlrProjectedGeometry(
            outline_segments=cached.simple_line_segments,
            outline_arcs=tuple(
                HlrProjectedArc(
                    start=a.start,
                    end=a.end,
                    center=a.center,
                    radius=a.radius,
                    extent_rad=a.extent_rad,
                    ccw=a.ccw,
                    full_circle=a.full_circle,
                )
                for a in cached.simple_arcs
            ),
            detail_segments=cached.detail_line_segments,
            detail_arcs=tuple(
                HlrProjectedArc(
                    start=a.start,
                    end=a.end,
                    center=a.center,
                    radius=a.radius,
                    extent_rad=a.extent_rad,
                    ccw=a.ccw,
                    full_circle=a.full_circle,
                )
                for a in cached.detail_arcs
            ),
        )

    def store(
        self,
        model_hash: str,
        side: Literal["top", "bottom"],
        pose_signature: tuple[float, ...],
        geometry: HlrProjectedGeometry,
    ) -> None:
        from .altium_cruncher_pcb_svg_assembly_projection import (
            AssemblyProjectedArc,
            AssemblyProjectedGeometry,
            _CACHE_KIND,
            _encode_geometry,
        )

        disk_key = self._disk_key(model_hash, side, pose_signature)
        svg_geom = AssemblyProjectedGeometry(
            simple_line_segments=geometry.outline_segments,
            simple_arcs=tuple(
                AssemblyProjectedArc(
                    start=a.start,
                    end=a.end,
                    center=a.center,
                    radius=a.radius,
                    extent_rad=a.extent_rad,
                    ccw=a.ccw,
                    full_circle=a.full_circle,
                )
                for a in geometry.outline_arcs
            ),
            detail_line_segments=geometry.detail_segments,
            detail_arcs=tuple(
                AssemblyProjectedArc(
                    start=a.start,
                    end=a.end,
                    center=a.center,
                    radius=a.radius,
                    extent_rad=a.extent_rad,
                    ccw=a.ccw,
                    full_circle=a.full_circle,
                )
                for a in geometry.detail_arcs
            ),
        )
        self._model_cache.store(_CACHE_KIND, disk_key, _encode_geometry(svg_geom))


def _style_section(
    styles: Mapping[str, Mapping[str, object]],
    *names: str,
) -> dict[str, object]:
    """Merge fallback style sections, with earlier ``names`` taking precedence."""
    merged: dict[str, object] = {}
    for name in reversed(names):
        section = styles.get(name)
        if isinstance(section, Mapping):
            merged.update(section)
    return merged


def _as_color_mode(value: object, default: VirtualColorMode) -> VirtualColorMode:
    if value is None:
        return default
    text = str(value).strip().lower()
    if text == "monochrome":
        return "monochrome"
    if text == "shaded":
        return "shaded"
    return default


def _as_outline_detail(
    value: object, default: AssemblyOutlineDetail = "simple"
) -> AssemblyOutlineDetail:
    if value is None:
        return default
    raw = str(value).strip().lower().replace("-", "_")
    if raw in {"detail", "detailed"}:
        return "detail"
    if raw in {"bounding_box", "bbox", "box", "bounds"}:
        return "bounding_box"
    return "simple"


def _diode_keywords(terms: list[str]) -> list[str]:
    cleaned = [t.strip() for t in terms if t.strip()]
    folded = {t.lower() for t in cleaned}
    if folded == _DEFAULT_DIODE_TERMS_LOWER and "1n" not in folded:
        cleaned.append("1n")
    return cleaned


def _authored_section(config: PcbSvgConfig, key: str) -> Mapping[str, object]:
    raw = config.authored_raw.get(key)
    return cast("Mapping[str, object]", raw) if isinstance(raw, Mapping) else {}


def _include_field(
    authored: Mapping[str, object],
    raw_keys: tuple[str, ...],
    value: object,
    default_value: object,
) -> bool:
    return any(k in authored and authored[k] is not None for k in raw_keys) or (
        value != default_value
    )


def _collect_authored_fields(
    authored: Mapping[str, object],
    obj: object,
    default: object,
    field_names: tuple[str, ...],
    *,
    skip_none: bool = False,
) -> dict[str, object]:
    out: dict[str, object] = {}
    for field_name in field_names:
        val = getattr(obj, field_name)
        if _include_field(authored, (field_name,), val, getattr(default, field_name)):
            if skip_none and val is None:
                continue
            out[field_name] = list(val) if isinstance(val, list) else val
    return out


def _mapped_component_override(
    comp_ov: object,
    attr_map: tuple[tuple[str, str, bool], ...],
) -> dict[str, object]:
    entry: dict[str, object] = {}
    for attr_name, target_key, as_bool in attr_map:
        val = getattr(comp_ov, attr_name)
        if val is not None:
            entry[target_key] = bool(val) if as_bool else val
    return entry


def _legacy_diodes_section(config: PcbSvgConfig) -> dict[str, object]:
    d_auth = _authored_section(config, "diodes")
    d = config.diodes
    d_def = PcbSvgDiodeConfig()
    d_sec = _collect_authored_fields(
        d_auth,
        d,
        d_def,
        (
            "cathode_parameter",
            "anode_parameter",
            "type_parameter",
            "color_parameter",
            "cathode_pad_names",
            "color_mode",
            "designator_prefixes",
        ),
    )
    if _include_field(
        d_auth,
        ("default_cathode_pad", "numeric_cathode_pad"),
        d.numeric_cathode_pad,
        d_def.numeric_cathode_pad,
    ):
        d_sec["default_cathode_pad"] = d.numeric_cathode_pad
    if _include_field(
        d_auth,
        ("keywords", "parameter_terms"),
        d.parameter_terms,
        d_def.parameter_terms,
    ):
        d_sec["keywords"] = _diode_keywords(d.parameter_terms)
    return d_sec


_LEGACY_OVERRIDE_SPECS: tuple[tuple[str, tuple[tuple[str, str, bool], ...]], ...] = (
    (
        "pin1",
        (
            ("pin1_enabled", "enabled", True),
            ("pin1_pad", "pad", False),
            ("pin1_style", "style", False),
            ("pin1_knockout", "knockout", False),
            ("pin1_symbol", "symbol", False),
            ("positive_pad", "positive_pad", False),
            ("negative_pad", "negative_pad", False),
        ),
    ),
    (
        "diodes",
        (
            ("diode", "enabled", True),
            ("cathode_pad", "cathode_pad", False),
            ("anode_pad", "anode_pad", False),
            ("diode_type", "diode_type", False),
            ("diode_color", "color", False),
        ),
    ),
    (
        "capacitors",
        (
            ("capacitor", "enabled", True),
            ("positive_pad", "positive_pad", False),
            ("negative_pad", "negative_pad", False),
            ("capacitor_polarized", "polarized", False),
            ("capacitor_color", "color", False),
        ),
    ),
    (
        "inductors",
        (
            ("inductor", "enabled", True),
            ("inductor_polarity_pad", "polarity_pad", False),
            ("inductor_polarized", "polarized", False),
            ("inductor_color", "color", False),
        ),
    ),
    (
        "resistors",
        (
            ("resistor", "enabled", True),
            ("resistor_style", "style", False),
            ("resistor_color", "color", False),
        ),
    ),
)


def _legacy_projection_override(projection: str) -> dict[str, object]:
    if projection == "none":
        return {"enabled": False}
    return {"enabled": True, "detail": _as_outline_detail(projection)}


def _legacy_component_overrides(
    config: PcbSvgConfig,
    sections: dict[str, dict[str, object]],
) -> None:
    per_family: dict[str, dict[str, object]] = {
        fam: {} for fam, _ in _LEGACY_OVERRIDE_SPECS
    }
    ao_ov: dict[str, object] = {}
    ad_ov: dict[str, bool] = {}

    for ref, comp_ov in config.components.items():
        for fam, attr_map in _LEGACY_OVERRIDE_SPECS:
            entry = _mapped_component_override(comp_ov, attr_map)
            if entry:
                per_family[fam][ref] = entry
        if comp_ov.projection is not None:
            ao_ov[ref] = _legacy_projection_override(comp_ov.projection)
        if comp_ov.show_designator is not None:
            ad_ov[ref] = bool(comp_ov.show_designator)

    for fam, ov in (
        *per_family.items(),
        ("assembly_outlines", ao_ov),
        ("assembly_designators", ad_ov),
    ):
        if ov:
            sections[fam]["overrides"] = ov


def _legacy_authored_virtual_layers(config: PcbSvgConfig) -> dict[str, object]:
    """Extract only authored (or programmatically mutated) legacy ``pcb.svg.config``
    fields in canonical ``VirtualLayersConfig`` shape so defaults never shadow an
    inherited sibling ``fab.jsonc``."""
    asm_auth = _authored_section(config, "assembly")
    asm = config.assembly
    asm_def = PcbSvgAssemblyConfig()
    vis_sec = _collect_authored_fields(
        asm_auth,
        asm,
        asm_def,
        (
            "exclude_kinds",
            "exclude_designator_prefixes",
            "outline_parameter",
            "designator_parameter",
            "pin1_parameter",
        ),
    )
    ao_sec: dict[str, object] = {}
    if _include_field(
        asm_auth,
        ("default_projection",),
        asm.default_projection,
        asm_def.default_projection,
    ):
        ao_sec["detail"] = _as_outline_detail(asm.default_projection)

    sections: dict[str, dict[str, object]] = {
        "visibility": vis_sec,
        "pin1": _collect_authored_fields(
            _authored_section(config, "pin1"),
            config.pin1,
            PcbSvgPin1Config(),
            (
                "pad_parameter",
                "positive_parameter",
                "negative_parameter",
                "exclude_designator_prefixes",
                "exclude_two_pin_prefixes",
                "diode_ak_labels",
                "style",
                "knockout",
                "grid_pad_fill",
                "dot_diameter_mm",
                "min_dot_diameter_mm",
                "max_dot_diameter_mm",
                "cap_polarity_labels",
                "inductor_polarity_markers",
                "label_orientation",
                "color_mode",
            ),
            skip_none=True,
        ),
        "diodes": _legacy_diodes_section(config),
        "capacitors": _collect_authored_fields(
            _authored_section(config, "capacitors"),
            config.capacitors,
            PcbSvgCapacitorConfig(),
            (
                "positive_parameter",
                "negative_parameter",
                "type_parameter",
                "color_parameter",
                "default_positive_pad",
                "include_non_polarized",
                "show_plus_sign",
                "color_mode",
                "designator_prefixes",
                "keywords",
            ),
        ),
        "inductors": _collect_authored_fields(
            _authored_section(config, "inductors"),
            config.inductors,
            PcbSvgInductorConfig(),
            (
                "polarity_parameter",
                "pin1_fallback_parameter",
                "type_parameter",
                "color_parameter",
                "include_non_polarized",
                "color_mode",
                "designator_prefixes",
                "keywords",
            ),
        ),
        "resistors": _collect_authored_fields(
            _authored_section(config, "resistors"),
            config.resistors,
            PcbSvgResistorConfig(),
            (
                "style",
                "style_parameter",
                "color_parameter",
                "color_mode",
                "designator_prefixes",
                "keywords",
            ),
        ),
        "assembly_outlines": ao_sec,
        "assembly_designators": {},
        "pad_labels": _collect_authored_fields(
            _authored_section(config, "pad_labels"),
            config.pad_labels,
            PcbSvgPadLabelConfig(),
            (
                "font_mode",
                "stroke_font",
                "font_family",
                "font_bold",
                "knockout",
                "fill_ratio",
                "min_height_mm",
                "max_height_mm",
                "skip_empty_designators",
                "skip_mechanical_pads",
                "include_through_hole",
                "color_mode",
            ),
        ),
    }
    _legacy_component_overrides(config, sections)
    return {name: sec for name, sec in sections.items() if sec}


def _non_default_style_section(
    styles: Mapping[str, Mapping[str, object]],
    baseline: Mapping[str, Mapping[str, object]],
    explicit: Mapping[str, Mapping[str, object]],
    *names: str,
) -> dict[str, object]:
    """Return only style keys that were explicitly authored or differ from ``baseline``."""
    merged = _style_section(styles, *names)
    base = _style_section(baseline, *names)
    exp = _style_section(explicit, *names)
    return {
        k: v
        for k, v in merged.items()
        if k in exp or k not in base or base[k] != v
    }


def _explicit_styles(
    config: PcbSvgConfig,
    view: PcbSvgViewConfig | None,
) -> dict[str, dict[str, object]]:
    out: dict[str, dict[str, object]] = {}
    raw_global = config.authored_raw.get("global")
    if isinstance(raw_global, Mapping):
        raw_styles = raw_global.get("styles")
        if isinstance(raw_styles, Mapping):
            for name, sec in raw_styles.items():
                if isinstance(sec, Mapping):
                    out[str(name)] = dict(cast("Mapping[str, object]", sec))
    if view is not None and view.styles:
        for name, sec in view.styles.items():
            if isinstance(sec, Mapping):
                out.setdefault(str(name), {}).update(
                    cast("Mapping[str, object]", sec)
                )
    return out


def _copy_float_styles(
    style_sec: Mapping[str, object],
    specs: tuple[tuple[str, str, float], ...],
) -> dict[str, object]:
    out: dict[str, object] = {}
    for src_key, dst_key, default in specs:
        if style_sec.get(src_key) is not None:
            out[dst_key] = style_float({"s": style_sec}, "s", src_key, default)
    return out


def _cutout_style_overrides(cutout_style: Mapping[str, object]) -> dict[str, object]:
    if not cutout_style:
        return {}
    c_sec = _copy_float_styles(
        cutout_style,
        (
            ("hatch_angle_deg", "hatch_angle_deg", 45.0),
            ("outline_width_mm", "outline_width_mm", 0.15),
            ("hatch_line_width_mm", "hatch_line_width_mm", 0.08),
            ("label_max_font_size_mm", "label_max_font_size_mm", 4.0),
            ("label_fill_ratio", "label_fill_ratio", 0.72),
            ("label_rotation_min_gain", "label_rotation_min_gain", 0.25),
        ),
    )
    if cutout_style.get("scope") is not None:
        raw_scope = str(cutout_style["scope"]).strip().lower()
        c_sec["scope"] = "all" if raw_scope == "all" else "interior"
    if cutout_style.get("hatch") is not None:
        c_sec["hatch"] = style_bool({"c": cutout_style}, "c", "hatch", True)
    pitch = cutout_style.get("hatch_pitch_mm", cutout_style.get("hatch_spacing_mm"))
    if pitch is not None:
        c_sec["hatch_pitch_mm"] = style_float({"c": {"p": pitch}}, "c", "p", 2.0)
    if cutout_style.get("label") is not None:
        c_sec["label"] = str(cutout_style["label"])
    if cutout_style.get("color_mode") is not None:
        c_sec["color_mode"] = _as_color_mode(cutout_style.get("color_mode"), "shaded")
    return c_sec


def _pin1_style_overrides(pin1_style_sec: Mapping[str, object]) -> dict[str, object]:
    if not pin1_style_sec:
        return {}
    p_sec = _copy_float_styles(
        pin1_style_sec,
        (
            ("min_dot_diameter_mm", "min_dot_diameter_mm", 0.25),
            ("dot_diameter_mm", "max_dot_diameter_mm", 0.55),
        ),
    )
    if pin1_style_sec.get("color_mode") is not None:
        p_sec["color_mode"] = _as_color_mode(
            pin1_style_sec.get("color_mode"), "monochrome"
        )
    return p_sec


def _view_style_virtual_overrides(
    styles: Mapping[str, Mapping[str, object]],
    view: PcbSvgViewConfig | None,
    *,
    baseline: Mapping[str, Mapping[str, object]] | None = None,
    explicit: Mapping[str, Mapping[str, object]] | None = None,
) -> dict[str, object]:
    """Extract view-level style overrides onto the canonical ``virtual_layers`` dict."""
    out: dict[str, object] = {}

    def _sec(*names: str) -> dict[str, object]:
        if baseline is None:
            return _style_section(styles, *names)
        return _non_default_style_section(styles, baseline, explicit or {}, *names)

    c_sec = _cutout_style_overrides(_sec("cutouts", "board_cutouts"))
    if c_sec:
        out["cutouts"] = c_sec

    p_sec = _pin1_style_overrides(_sec("pin1", "pin1_marker"))
    if p_sec:
        out["pin1"] = p_sec

    for fam in ("diodes", "capacitors", "inductors", "resistors", "pad_labels"):
        sec = _sec(fam)
        if sec.get("color_mode") is not None:
            out[fam] = {"color_mode": _as_color_mode(sec.get("color_mode"), "shaded")}

    ao_sec = _copy_float_styles(
        _sec("assembly_outlines", "assembly_hlr"),
        (("line_width_mm", "stroke_width_mm", 0.12),),
    )
    if view is not None and view.assembly_hlr_mode:
        ao_sec["detail"] = _as_outline_detail(view.assembly_hlr_mode)
    if ao_sec:
        out["assembly_outlines"] = ao_sec

    ad_sec = _copy_float_styles(
        _sec("assembly_designators"),
        (
            ("min_font_size_mm", "min_font_size_mm", 0.08),
            ("max_font_size_mm", "max_font_size_mm", 2.40),
            ("fill_ratio", "fill_ratio", 0.78),
            ("oblique_min_aspect_ratio", "oblique_min_aspect_ratio", 1.2),
        ),
    )
    if ad_sec:
        out["assembly_designators"] = ad_sec

    return out


def resolve_pcb_svg_virtual_settings(
    config: PcbSvgConfig,
    styles: Mapping[str, Mapping[str, object]] | None = None,
    *,
    view: PcbSvgViewConfig | None = None,
) -> VirtualLayerSettings:
    """Resolve effective ``VirtualLayerSettings`` for a ``PcbSvgConfig`` + optional view/styles."""
    baseline_styles = default_pcb_svg_styles()
    merged: dict[str, object] = deep_merge_mappings(
        _PCB_SVG_VIRTUAL_DEFAULTS,
        _view_style_virtual_overrides(baseline_styles, None),
    )

    if config.inherited_virtual_layers:
        inherited = normalize_virtual_layer_raw(
            strip_virtual_layer_enabled_flags(config.inherited_virtual_layers)
        )
        merged = deep_merge_mappings(merged, inherited)

    legacy = normalize_virtual_layer_raw(_legacy_authored_virtual_layers(config))
    if legacy:
        merged = deep_merge_mappings(merged, legacy)

    if config.virtual_layers:
        authored_vl = normalize_virtual_layer_raw(config.virtual_layers)
        merged = deep_merge_mappings(merged, authored_vl)

    if styles or view is not None:
        style_ov = _view_style_virtual_overrides(
            styles or {},
            view,
            baseline=baseline_styles,
            explicit=_explicit_styles(config, view),
        )
        if style_ov:
            merged = deep_merge_mappings(merged, style_ov)

    settings = resolve_virtual_layer_settings(merged)
    if settings.pin1.max_dot_diameter_mm < settings.pin1.min_dot_diameter_mm:
        from dataclasses import replace

        settings = replace(
            settings,
            pin1=replace(
                settings.pin1,
                max_dot_diameter_mm=settings.pin1.min_dot_diameter_mm,
            ),
        )
    return settings


def build_pcb_svg_virtual_options(
    config: PcbSvgConfig,
    styles: Mapping[str, Mapping[str, object]],
    *,
    view: PcbSvgViewConfig | None = None,
    excluded_designators: frozenset[str] = frozenset(),
    model_cache: PcbSvgModelCache | None = None,
    layer_key: str | None = None,
) -> tuple[VirtualLayerOptions, dict[str, VirtualItemStyle]]:
    """Map ``PcbSvgConfig`` + view styles + DNP exclusions + disk cache to
    ``(VirtualLayerOptions, virtual_style_overrides)``."""
    settings = resolve_pcb_svg_virtual_settings(config, styles, view=view)
    hlr_cache: AssemblyHlrCache | None = (
        PcbSvgAssemblyHlrCache(model_cache) if model_cache is not None else None
    )
    virtual_options = build_virtual_layer_options(
        settings,
        excluded_designators=excluded_designators,
        hlr_cache=hlr_cache,
    )
    style_overrides = _build_style_overrides(
        styles,
        layer_key=layer_key,
        pin1_color_mode=settings.pin1.color_mode,
    )
    return virtual_options, style_overrides


def _cutout_item_styles(
    styles: Mapping[str, Mapping[str, object]],
) -> dict[str, VirtualItemStyle]:
    sec = _style_section(styles, "cutouts", "board_cutouts")
    outline_color = style_color({"c": sec}, "c", "#D71920")
    hatch_color = str(sec.get("hatch_color") or "") or outline_color
    label_color = str(sec.get("label_color") or "") or outline_color
    dash_nm: tuple[float, ...] = ()
    if str(sec.get("outline_style") or "").strip().lower() == "dashed":
        dash = max(0.05, style_float({"c": sec}, "c", "outline_dash_mm", 1.5))
        dash_nm = (dash * _MM_TO_NM, dash * _MM_TO_NM)
    return {
        "cutout_outline": VirtualItemStyle(
            stroke=outline_color,
            opacity=style_float({"c": sec}, "c", "outline_opacity", 1.0),
            dash_array_nm=dash_nm,
        ),
        "cutout_hatch": VirtualItemStyle(
            stroke=hatch_color,
            opacity=style_float({"c": sec}, "c", "hatch_opacity", 0.55),
        ),
        "cutout_label": VirtualItemStyle(
            fill=label_color,
            stroke=label_color,
            opacity=style_float({"c": sec}, "c", "label_opacity", 1.0),
        ),
    }


def _pin1_item_styles(
    styles: Mapping[str, Mapping[str, object]],
    pin1_color_mode: VirtualColorMode,
) -> dict[str, VirtualItemStyle]:
    sec = _style_section(styles, "pin1", "pin1_marker")
    diode_opacity = style_float({"p": sec}, "p", "diode_label_opacity", 0.5)
    if pin1_color_mode != "monochrome":
        return {"pin1_diode_label": VirtualItemStyle(opacity=diode_opacity)}
    color = style_color({"p": sec}, "p", "#FF0000bb")
    return {
        "*": VirtualItemStyle(fill=color, stroke=color, halo_width_nm=0.0),
        "pin1_marker": VirtualItemStyle(fill=color, stroke=None, halo_width_nm=0.0),
        "pin1_diode_label": VirtualItemStyle(
            fill=color, stroke=color, halo_width_nm=0.0, opacity=diode_opacity
        ),
        "pin1_polarity_label": VirtualItemStyle(
            fill=color, stroke=color, halo_width_nm=0.0, opacity=diode_opacity
        ),
    }


def _single_color_item_styles(
    sec: Mapping[str, object], default_color: str
) -> dict[str, VirtualItemStyle]:
    color = style_color({"s": sec}, "s", default_color)
    raw_op = sec.get("opacity")
    opacity = float(raw_op) if isinstance(raw_op, (int, float)) else None
    return {"*": VirtualItemStyle(stroke=color, fill=color, opacity=opacity)}


def _build_style_overrides(
    styles: Mapping[str, Mapping[str, object]],
    *,
    layer_key: str | None,
    pin1_color_mode: VirtualColorMode,
) -> dict[str, VirtualItemStyle]:
    canonical = canonical_virtual_layer_key(layer_key) if layer_key else None
    if canonical == "CUTOUTS":
        return _cutout_item_styles(styles)
    if canonical in {"PIN1_TOP", "PIN1_BOTTOM"}:
        return _pin1_item_styles(styles, pin1_color_mode)
    if canonical in {"ASSEMBLY_OUTLINES_TOP", "ASSEMBLY_OUTLINES_BOTTOM"}:
        return _single_color_item_styles(
            _style_section(styles, "assembly_outlines", "assembly_hlr"), "#1F2937"
        )
    if canonical in {"PAD_LABELS_TOP", "PAD_LABELS_BOTTOM"}:
        sec = _style_section(styles, "pad_labels")
        return _single_color_item_styles(sec, "#0284C7") if sec else {}
    return {}


__all__ = [
    "PcbSvgAssemblyHlrCache",
    "build_pcb_svg_virtual_options",
    "resolve_pcb_svg_virtual_settings",
]
