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
import hashlib
import json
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
    "font_mode": "stroke",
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
            AssemblyProjectionOptions,
            _CACHE_POLICY,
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
        )
        key = (
            str(model_hash),
            str(side),
            str(opts.projection_algorithm or ""),
            str(opts.outline_algorithm or ""),
            json.dumps(dict(opts.fast or {}), sort_keys=True, allow_nan=False),
            int(max(0, opts.round_digits)),
            bool(opts.include_visible),
            bool(opts.include_outline),
            None,
            None,
            None,
            (),
            tuple(float(v) for v in pose_signature),
        )
        _ = _CACHE_POLICY
        _ = hashlib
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


def _legacy_authored_virtual_layers(config: PcbSvgConfig) -> dict[str, object]:
    """Extract only authored (or programmatically mutated) legacy ``pcb.svg.config``
    fields in canonical ``VirtualLayersConfig`` shape so defaults never shadow an
    inherited sibling ``fab.jsonc``."""
    out: dict[str, object] = {}

    # 1. assembly -> visibility + assembly_outlines
    asm_auth = _authored_section(config, "assembly")
    asm = config.assembly
    asm_def = PcbSvgAssemblyConfig()
    vis_sec: dict[str, object] = {}
    if _include_field(
        asm_auth, ("exclude_kinds",), asm.exclude_kinds, asm_def.exclude_kinds
    ):
        vis_sec["exclude_kinds"] = list(asm.exclude_kinds)
    if _include_field(
        asm_auth,
        ("exclude_designator_prefixes",),
        asm.exclude_designator_prefixes,
        asm_def.exclude_designator_prefixes,
    ):
        vis_sec["exclude_designator_prefixes"] = list(asm.exclude_designator_prefixes)
    if _include_field(
        asm_auth,
        ("outline_parameter",),
        asm.outline_parameter,
        asm_def.outline_parameter,
    ):
        vis_sec["outline_parameter"] = asm.outline_parameter
    if _include_field(
        asm_auth,
        ("designator_parameter",),
        asm.designator_parameter,
        asm_def.designator_parameter,
    ):
        vis_sec["designator_parameter"] = asm.designator_parameter
    if _include_field(
        asm_auth, ("pin1_parameter",), asm.pin1_parameter, asm_def.pin1_parameter
    ):
        vis_sec["pin1_parameter"] = asm.pin1_parameter

    ao_sec: dict[str, object] = {}
    if _include_field(
        asm_auth,
        ("default_projection",),
        asm.default_projection,
        asm_def.default_projection,
    ):
        ao_sec["detail"] = _as_outline_detail(asm.default_projection)

    # 2. pin1
    p_auth = _authored_section(config, "pin1")
    p = config.pin1
    p_def = PcbSvgPin1Config()
    p_sec: dict[str, object] = {}
    for field_name in (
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
        "color_mode",
    ):
        val = getattr(p, field_name)
        if _include_field(p_auth, (field_name,), val, getattr(p_def, field_name)):
            if val is not None:
                p_sec[field_name] = list(val) if isinstance(val, list) else val

    # 3. diodes
    d_auth = _authored_section(config, "diodes")
    d = config.diodes
    d_def = PcbSvgDiodeConfig()
    d_sec: dict[str, object] = {}
    for field_name in (
        "cathode_parameter",
        "anode_parameter",
        "type_parameter",
        "color_parameter",
        "cathode_pad_names",
        "color_mode",
        "designator_prefixes",
    ):
        val = getattr(d, field_name)
        if _include_field(d_auth, (field_name,), val, getattr(d_def, field_name)):
            d_sec[field_name] = list(val) if isinstance(val, list) else val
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

    # 4. capacitors
    c_auth = _authored_section(config, "capacitors")
    c = config.capacitors
    c_def = PcbSvgCapacitorConfig()
    c_sec: dict[str, object] = {}
    for field_name in (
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
    ):
        val = getattr(c, field_name)
        if _include_field(c_auth, (field_name,), val, getattr(c_def, field_name)):
            c_sec[field_name] = list(val) if isinstance(val, list) else val

    # 5. inductors
    i_auth = _authored_section(config, "inductors")
    i = config.inductors
    i_def = PcbSvgInductorConfig()
    i_sec: dict[str, object] = {}
    for field_name in (
        "polarity_parameter",
        "pin1_fallback_parameter",
        "type_parameter",
        "color_parameter",
        "include_non_polarized",
        "color_mode",
        "designator_prefixes",
        "keywords",
    ):
        val = getattr(i, field_name)
        if _include_field(i_auth, (field_name,), val, getattr(i_def, field_name)):
            i_sec[field_name] = list(val) if isinstance(val, list) else val

    # 6. resistors
    r_auth = _authored_section(config, "resistors")
    r = config.resistors
    r_def = PcbSvgResistorConfig()
    r_sec: dict[str, object] = {}
    for field_name in (
        "style",
        "style_parameter",
        "color_parameter",
        "color_mode",
        "designator_prefixes",
        "keywords",
    ):
        val = getattr(r, field_name)
        if _include_field(r_auth, (field_name,), val, getattr(r_def, field_name)):
            r_sec[field_name] = list(val) if isinstance(val, list) else val

    # 7. pad_labels
    pl_auth = _authored_section(config, "pad_labels")
    pl = config.pad_labels
    pl_def = PcbSvgPadLabelConfig()
    pl_sec: dict[str, object] = {}
    for field_name in (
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
    ):
        val = getattr(pl, field_name)
        if _include_field(pl_auth, (field_name,), val, getattr(pl_def, field_name)):
            pl_sec[field_name] = val

    # 8. components.<REF> -> per-family overrides (preserving tri-state enabled=None)
    p_ov: dict[str, dict[str, object]] = {}
    d_ov: dict[str, dict[str, object]] = {}
    c_ov: dict[str, dict[str, object]] = {}
    i_ov: dict[str, dict[str, object]] = {}
    r_ov: dict[str, dict[str, object]] = {}
    ao_ov: dict[str, dict[str, object]] = {}
    ad_ov: dict[str, bool] = {}

    for ref, comp_ov in config.components.items():
        pin1_entry: dict[str, object] = {}
        if comp_ov.pin1_enabled is not None:
            pin1_entry["enabled"] = bool(comp_ov.pin1_enabled)
        if comp_ov.pin1_pad is not None:
            pin1_entry["pad"] = comp_ov.pin1_pad
        if comp_ov.pin1_style is not None:
            pin1_entry["style"] = comp_ov.pin1_style
        if comp_ov.pin1_knockout is not None:
            pin1_entry["knockout"] = comp_ov.pin1_knockout
        if comp_ov.pin1_symbol is not None:
            pin1_entry["symbol"] = comp_ov.pin1_symbol
        if comp_ov.positive_pad is not None:
            pin1_entry["positive_pad"] = comp_ov.positive_pad
        if comp_ov.negative_pad is not None:
            pin1_entry["negative_pad"] = comp_ov.negative_pad
        if pin1_entry:
            p_ov[ref] = pin1_entry

        diode_entry: dict[str, object] = {}
        if comp_ov.diode is not None:
            diode_entry["enabled"] = bool(comp_ov.diode)
        if comp_ov.cathode_pad is not None:
            diode_entry["cathode_pad"] = comp_ov.cathode_pad
        if comp_ov.anode_pad is not None:
            diode_entry["anode_pad"] = comp_ov.anode_pad
        if comp_ov.diode_type is not None:
            diode_entry["diode_type"] = comp_ov.diode_type
        if comp_ov.diode_color is not None:
            diode_entry["color"] = comp_ov.diode_color
        if diode_entry:
            d_ov[ref] = diode_entry

        cap_entry: dict[str, object] = {}
        if comp_ov.capacitor is not None:
            cap_entry["enabled"] = bool(comp_ov.capacitor)
        if comp_ov.positive_pad is not None:
            cap_entry["positive_pad"] = comp_ov.positive_pad
        if comp_ov.negative_pad is not None:
            cap_entry["negative_pad"] = comp_ov.negative_pad
        if comp_ov.capacitor_polarized is not None:
            cap_entry["polarized"] = comp_ov.capacitor_polarized
        if comp_ov.capacitor_color is not None:
            cap_entry["color"] = comp_ov.capacitor_color
        if cap_entry:
            c_ov[ref] = cap_entry

        ind_entry: dict[str, object] = {}
        if comp_ov.inductor is not None:
            ind_entry["enabled"] = bool(comp_ov.inductor)
        if comp_ov.inductor_polarity_pad is not None:
            ind_entry["polarity_pad"] = comp_ov.inductor_polarity_pad
        if comp_ov.inductor_polarized is not None:
            ind_entry["polarized"] = comp_ov.inductor_polarized
        if comp_ov.inductor_color is not None:
            ind_entry["color"] = comp_ov.inductor_color
        if ind_entry:
            i_ov[ref] = ind_entry

        res_entry: dict[str, object] = {}
        if comp_ov.resistor is not None:
            res_entry["enabled"] = bool(comp_ov.resistor)
        if comp_ov.resistor_style is not None:
            res_entry["style"] = comp_ov.resistor_style
        if comp_ov.resistor_color is not None:
            res_entry["color"] = comp_ov.resistor_color
        if res_entry:
            r_ov[ref] = res_entry

        if comp_ov.projection is not None:
            if comp_ov.projection == "none":
                ao_ov[ref] = {"enabled": False}
            else:
                ao_ov[ref] = {
                    "enabled": True,
                    "detail": _as_outline_detail(comp_ov.projection),
                }
        if comp_ov.show_designator is not None:
            ad_ov[ref] = bool(comp_ov.show_designator)

    if p_ov:
        p_sec["overrides"] = p_ov
    if d_ov:
        d_sec["overrides"] = d_ov
    if c_ov:
        c_sec["overrides"] = c_ov
    if i_ov:
        i_sec["overrides"] = i_ov
    if r_ov:
        r_sec["overrides"] = r_ov
    if ao_ov:
        ao_sec["overrides"] = ao_ov

    ad_sec: dict[str, object] = {}
    if ad_ov:
        ad_sec["overrides"] = ad_ov

    if vis_sec:
        out["visibility"] = vis_sec
    if p_sec:
        out["pin1"] = p_sec
    if d_sec:
        out["diodes"] = d_sec
    if c_sec:
        out["capacitors"] = c_sec
    if i_sec:
        out["inductors"] = i_sec
    if r_sec:
        out["resistors"] = r_sec
    if ao_sec:
        out["assembly_outlines"] = ao_sec
    if ad_sec:
        out["assembly_designators"] = ad_sec
    if pl_sec:
        out["pad_labels"] = pl_sec

    return out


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

    cutout_style = _sec("cutouts", "board_cutouts")
    if cutout_style:
        c_sec: dict[str, object] = {}
        if cutout_style.get("scope") is not None:
            raw_scope = str(cutout_style["scope"]).strip().lower()
            c_sec["scope"] = "all" if raw_scope == "all" else "interior"
        if cutout_style.get("hatch") is not None:
            c_sec["hatch"] = style_bool({"c": cutout_style}, "c", "hatch", True)
        if cutout_style.get("hatch_angle_deg") is not None:
            c_sec["hatch_angle_deg"] = style_float(
                {"c": cutout_style}, "c", "hatch_angle_deg", 45.0
            )
        if (
            cutout_style.get("hatch_pitch_mm") is not None
            or cutout_style.get("hatch_spacing_mm") is not None
        ):
            pitch = cutout_style.get(
                "hatch_pitch_mm", cutout_style.get("hatch_spacing_mm", 2.0)
            )
            c_sec["hatch_pitch_mm"] = style_float({"c": {"p": pitch}}, "c", "p", 2.0)
        if "label" in cutout_style and cutout_style.get("label") is not None:
            c_sec["label"] = str(cutout_style["label"])
        if cutout_style.get("outline_width_mm") is not None:
            c_sec["outline_width_mm"] = style_float(
                {"c": cutout_style}, "c", "outline_width_mm", 0.15
            )
        if cutout_style.get("hatch_line_width_mm") is not None:
            c_sec["hatch_line_width_mm"] = style_float(
                {"c": cutout_style}, "c", "hatch_line_width_mm", 0.08
            )
        if cutout_style.get("label_max_font_size_mm") is not None:
            c_sec["label_max_font_size_mm"] = style_float(
                {"c": cutout_style}, "c", "label_max_font_size_mm", 4.0
            )
        if cutout_style.get("label_fill_ratio") is not None:
            c_sec["label_fill_ratio"] = style_float(
                {"c": cutout_style}, "c", "label_fill_ratio", 0.72
            )
        if cutout_style.get("label_rotation_min_gain") is not None:
            c_sec["label_rotation_min_gain"] = style_float(
                {"c": cutout_style}, "c", "label_rotation_min_gain", 0.25
            )
        if cutout_style.get("color_mode") is not None:
            c_sec["color_mode"] = _as_color_mode(
                cutout_style.get("color_mode"), "shaded"
            )
        if c_sec:
            out["cutouts"] = c_sec

    pin1_style_sec = _sec("pin1", "pin1_marker")
    if pin1_style_sec:
        p_sec: dict[str, object] = {}
        if pin1_style_sec.get("color_mode") is not None:
            p_sec["color_mode"] = _as_color_mode(
                pin1_style_sec.get("color_mode"), "monochrome"
            )
        if pin1_style_sec.get("min_dot_diameter_mm") is not None:
            p_sec["min_dot_diameter_mm"] = style_float(
                {"p": pin1_style_sec}, "p", "min_dot_diameter_mm", 0.25
            )
        if pin1_style_sec.get("dot_diameter_mm") is not None:
            p_sec["max_dot_diameter_mm"] = style_float(
                {"p": pin1_style_sec}, "p", "dot_diameter_mm", 0.55
            )
        if p_sec:
            out["pin1"] = p_sec

    for fam in ("diodes", "capacitors", "inductors", "resistors", "pad_labels"):
        sec = _sec(fam)
        if sec.get("color_mode") is not None:
            out[fam] = {"color_mode": _as_color_mode(sec.get("color_mode"), "shaded")}

    ao_sec: dict[str, object] = {}
    if view is not None and view.assembly_hlr_mode:
        ao_sec["detail"] = _as_outline_detail(view.assembly_hlr_mode)
    asm_style_sec = _sec("assembly_outlines", "assembly_hlr")
    if asm_style_sec.get("line_width_mm") is not None:
        ao_sec["stroke_width_mm"] = style_float(
            {"a": asm_style_sec}, "a", "line_width_mm", 0.12
        )
    if ao_sec:
        out["assembly_outlines"] = ao_sec

    des_style_sec = _sec("assembly_designators")
    if des_style_sec:
        ad_sec: dict[str, object] = {}
        if des_style_sec.get("min_font_size_mm") is not None:
            ad_sec["min_font_size_mm"] = style_float(
                {"d": des_style_sec}, "d", "min_font_size_mm", 0.08
            )
        if des_style_sec.get("max_font_size_mm") is not None:
            ad_sec["max_font_size_mm"] = style_float(
                {"d": des_style_sec}, "d", "max_font_size_mm", 2.40
            )
        if des_style_sec.get("fill_ratio") is not None:
            ad_sec["fill_ratio"] = style_float(
                {"d": des_style_sec}, "d", "fill_ratio", 0.78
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


def _build_style_overrides(
    styles: Mapping[str, Mapping[str, object]],
    *,
    layer_key: str | None,
    pin1_color_mode: VirtualColorMode,
) -> dict[str, VirtualItemStyle]:
    canonical = canonical_virtual_layer_key(layer_key) if layer_key else None
    overrides: dict[str, VirtualItemStyle] = {}

    if canonical == "CUTOUTS":
        sec = _style_section(styles, "cutouts", "board_cutouts")
        outline_color = style_color({"c": sec}, "c", "#D71920")
        hatch_color = str(sec.get("hatch_color") or "") or outline_color
        label_color = str(sec.get("label_color") or "") or outline_color
        outline_opacity = style_float({"c": sec}, "c", "outline_opacity", 1.0)
        hatch_opacity = style_float({"c": sec}, "c", "hatch_opacity", 0.55)
        label_opacity = style_float({"c": sec}, "c", "label_opacity", 1.0)
        dash_nm: tuple[float, ...] = ()
        if str(sec.get("outline_style") or "").strip().lower() == "dashed":
            dash = max(0.05, style_float({"c": sec}, "c", "outline_dash_mm", 1.5))
            dash_nm = (dash * _MM_TO_NM, dash * _MM_TO_NM)
        overrides["cutout_outline"] = VirtualItemStyle(
            stroke=outline_color,
            opacity=outline_opacity,
            dash_array_nm=dash_nm,
        )
        overrides["cutout_hatch"] = VirtualItemStyle(
            stroke=hatch_color,
            opacity=hatch_opacity,
        )
        overrides["cutout_label"] = VirtualItemStyle(
            fill=label_color,
            stroke=label_color,
            opacity=label_opacity,
        )
        return overrides

    if canonical in {"PIN1_TOP", "PIN1_BOTTOM"}:
        sec = _style_section(styles, "pin1", "pin1_marker")
        diode_opacity = style_float({"p": sec}, "p", "diode_label_opacity", 0.5)
        if pin1_color_mode == "monochrome":
            color = style_color({"p": sec}, "p", "#FF0000bb")
            overrides["*"] = VirtualItemStyle(
                fill=color,
                stroke=color,
                halo_width_nm=0.0,
            )
            overrides["pin1_marker"] = VirtualItemStyle(
                fill=color,
                stroke=None,
                halo_width_nm=0.0,
            )
            overrides["pin1_diode_label"] = VirtualItemStyle(
                fill=color,
                stroke=color,
                halo_width_nm=0.0,
                opacity=diode_opacity,
            )
            overrides["pin1_polarity_label"] = VirtualItemStyle(
                fill=color,
                stroke=color,
                halo_width_nm=0.0,
                opacity=diode_opacity,
            )
        else:
            overrides["pin1_diode_label"] = VirtualItemStyle(opacity=diode_opacity)
        return overrides

    if canonical in {"ASSEMBLY_OUTLINES_TOP", "ASSEMBLY_OUTLINES_BOTTOM"}:
        sec = _style_section(styles, "assembly_outlines", "assembly_hlr")
        color = style_color({"a": sec}, "a", "#1F2937")
        raw_op = sec.get("opacity")
        opacity = float(raw_op) if isinstance(raw_op, (int, float)) else None
        overrides["*"] = VirtualItemStyle(stroke=color, fill=color, opacity=opacity)
        return overrides

    if canonical in {"PAD_LABELS_TOP", "PAD_LABELS_BOTTOM"}:
        sec = _style_section(styles, "pad_labels")
        if sec:
            color = style_color({"p": sec}, "p", "#0284C7")
            raw_op = sec.get("opacity")
            opacity = float(raw_op) if isinstance(raw_op, (int, float)) else None
            overrides["*"] = VirtualItemStyle(
                stroke=color,
                fill=color,
                opacity=opacity,
            )
        return overrides

    return overrides


__all__ = [
    "PcbSvgAssemblyHlrCache",
    "build_pcb_svg_virtual_options",
    "resolve_pcb_svg_virtual_settings",
]
