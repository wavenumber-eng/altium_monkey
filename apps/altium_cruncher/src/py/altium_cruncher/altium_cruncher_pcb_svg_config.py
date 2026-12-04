"""Versioned PCB SVG config adaptation and neutral runtime models."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from .contracts.pcb_svg import (
    config_default,
    config_metadata,
    decode_pcb_svg_config,
)

from altium_monkey.altium_pcb_layer_ref import PcbLayerRef
from altium_monkey.altium_record_types import PcbLayer
from altium_monkey.fab.virtual import VIRTUAL_LAYER_ALIASES, VIRTUAL_LAYER_KEYS

from altium_cruncher.altium_cruncher_pcb_layer_resolve import (
    resolve_pcb_layer_ref,
)
from altium_cruncher.config_json import JsoncCommentMap, render_commented_jsonc

PCB_SVG_CONFIG_FILENAME = "pcb.svg.config"
PCB_SVG_CONFIG_SCHEMA = cast(str, config_metadata()["schema"])
PCB_SVG_CONFIG_LEGACY_SCHEMAS = frozenset({"pcb.svg.config.a0"})
PCB_DEFAULT_SVG_SCALE = cast(float, config_default("global", "svg_scale"))
PCB_SVG_CANVAS_BOUNDS_MODES = frozenset({"board_outline", "all_geometry"})
PCB_SVG_COMPONENT_PROJECTION_MODES = frozenset(
    {"detail", "outline", "simple", "bounding_box", "none"}
)
PCB_SVG_COMPONENT_SIDES = frozenset({"top", "bottom"})

PCB_SVG_SPECIAL_LAYERS = frozenset(
    {
        *cast(list[str], config_metadata()["special-layers"]),
        *VIRTUAL_LAYER_KEYS,
        *VIRTUAL_LAYER_ALIASES,
    }
)

_STYLE_ORDER = tuple(cast(list[str], config_metadata()["style-order"]))

_PCB_SVG_CONFIG_COMMENTS = cast(JsoncCommentMap, config_metadata()["jsonc-comments"])

_PCB_SVG_CONFIG_KEY_COMMENTS = cast(
    Mapping[str, str | Sequence[str]], config_metadata()["jsonc-key-comments"]
)


def _coerce_bool(value: object, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    raise ValueError(f"Invalid boolean value in pcb-svg config: {value!r}")


def _coerce_float(value: object, default: float) -> float:
    if value is None:
        return float(default)
    if not isinstance(value, (int, float, str)):
        raise ValueError(f"Invalid numeric value in pcb-svg config: {value!r}")
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid numeric value in pcb-svg config: {value!r}") from exc


def _coerce_nonnegative_float(
    value: object, default: float, *, field_name: str
) -> float:
    result = _coerce_float(value, default)
    if result < 0.0:
        raise ValueError(f"pcb-svg config field '{field_name}' must be non-negative")
    return result


def _coerce_optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _coerce_str_list(value: object, *, field_name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"pcb-svg config field '{field_name}' must be an array")
    result: list[str] = []
    for item in value:
        text = str(item).strip()
        if text:
            result.append(_normalize_layer_token(text))
    return result


def _coerce_raw_str_list(
    value: object,
    default: list[str],
    *,
    field_name: str,
) -> list[str]:
    if value is None:
        return list(default)
    if not isinstance(value, list):
        raise ValueError(f"pcb-svg config field '{field_name}' must be an array")
    return [str(item).strip() for item in value if str(item).strip()]


def _coerce_projection_mode(value: object, default: str, *, field_name: str) -> str:
    raw = str(value or default).strip().lower().replace("-", "_")
    aliases = {
        "simple": "outline",
        "silhouette": "outline",
        "profile": "outline",
        "bbox": "bounding_box",
        "box": "bounding_box",
        "bounds": "bounding_box",
        "off": "none",
        "disabled": "none",
    }
    mode = aliases.get(raw, raw)
    if mode not in PCB_SVG_COMPONENT_PROJECTION_MODES:
        raise ValueError(
            f"pcb-svg config field '{field_name}' must be one of: "
            + ", ".join(sorted(PCB_SVG_COMPONENT_PROJECTION_MODES))
        )
    return mode


def _coerce_component_side(value: object, *, field_name: str) -> str | None:
    raw = str(value or "").strip().lower()
    if not raw:
        return None
    aliases = {"toplayer": "top", "bottomlayer": "bottom"}
    side = aliases.get(raw.replace("_", "").replace("-", ""), raw)
    if side not in PCB_SVG_COMPONENT_SIDES:
        raise ValueError(
            f"pcb-svg config field '{field_name}' must be 'top' or 'bottom'"
        )
    return side


def _normalize_layer_token(value: str) -> str:
    token = value.strip()
    if not token:
        raise ValueError("Empty layer token in pcb-svg config")
    normalized = token.upper().replace(" ", "_").replace("-", "_")
    aliases = {
        "TOP_LAYER": "TOP",
        "BOTTOM_LAYER": "BOTTOM",
        "TOPSILK": "TOPOVERLAY",
        "BOTTOMSILK": "BOTTOMOVERLAY",
        "TOP_SILK": "TOPOVERLAY",
        "BOTTOM_SILK": "BOTTOMOVERLAY",
        "TOP_SILKSCREEN": "TOPOVERLAY",
        "BOTTOM_SILKSCREEN": "BOTTOMOVERLAY",
        "TOP_MASK": "TOPSOLDER",
        "BOTTOM_MASK": "BOTTOMSOLDER",
        "TOP_PASTE_MASK": "TOPPASTE",
        "BOTTOM_PASTE_MASK": "BOTTOMPASTE",
        "CUTOUT": "BOARD_CUTOUTS",
        "OUTLINE": "BOARD_OUTLINE",
        "BOARD_PROFILE": "BOARD_OUTLINE",
        "HLR_TOP": "ASSEMBLY_HLR_TOP",
        "HLR_BOTTOM": "ASSEMBLY_HLR_BOTTOM",
        "ASSEMBLY_OUTLINE_TOP": "ASSEMBLY_OUTLINES_TOP",
        "ASSEMBLY_OUTLINE_BOTTOM": "ASSEMBLY_OUTLINES_BOTTOM",
        "DESIGNATORS_TOP": "ASSEMBLY_DESIGNATORS_TOP",
        "DESIGNATORS_BOTTOM": "ASSEMBLY_DESIGNATORS_BOTTOM",
        "ASSEMBLY_DESIGNATOR_TOP": "ASSEMBLY_DESIGNATORS_TOP",
        "ASSEMBLY_DESIGNATOR_BOTTOM": "ASSEMBLY_DESIGNATORS_BOTTOM",
        "PIN_1_TOP": "PIN1_TOP",
        "PIN_1_BOTTOM": "PIN1_BOTTOM",
        "POLARITY_TOP": "PIN1_TOP",
        "POLARITY_BOTTOM": "PIN1_BOTTOM",
        "DIODE_TOP": "DIODES_TOP",
        "DIODE_BOTTOM": "DIODES_BOTTOM",
        "CAPACITOR_TOP": "CAPACITORS_TOP",
        "CAPACITOR_BOTTOM": "CAPACITORS_BOTTOM",
        "INDUCTOR_TOP": "INDUCTORS_TOP",
        "INDUCTOR_BOTTOM": "INDUCTORS_BOTTOM",
        "RESISTOR_TOP": "RESISTORS_TOP",
        "RESISTOR_BOTTOM": "RESISTORS_BOTTOM",
        "PAD_LABEL_TOP": "PAD_LABELS_TOP",
        "PAD_LABEL_BOTTOM": "PAD_LABELS_BOTTOM",
    }
    return aliases.get(normalized, normalized)


def _parse_single_pcb_layer_selector(token: str) -> str:
    normalized = _normalize_layer_token(token)
    compact = normalized.replace("_", "")
    numeric_token = compact[1:] if compact.startswith("L") else compact
    if numeric_token.isdigit():
        try:
            return PcbLayer(int(numeric_token)).to_json_name()
        except ValueError as exc:
            raise ValueError(f"Unknown PCB layer id in --layers: {token}") from exc
    if normalized in PCB_SVG_SPECIAL_LAYERS:
        return normalized
    try:
        return resolve_pcb_layer_ref(normalized).token
    except ValueError as exc:
        raise ValueError(f"Unknown PCB layer token in --layers: {token}") from exc


def parse_pcb_layer_selector(raw_layers: str | None) -> list[str] | None:
    """Parse CLI layer selectors into canonical renderer layer tokens."""
    if raw_layers is None:
        return None

    tokens = [token.strip() for token in raw_layers.split(",") if token.strip()]
    if not tokens:
        raise ValueError("--layers was provided but no valid layer tokens were found")

    resolved: list[str] = []
    for token in tokens:
        normalized = _parse_single_pcb_layer_selector(token)
        if normalized not in resolved:
            resolved.append(normalized)
    return resolved


def pcb_svg_layer_ref_from_token(token: str) -> PcbLayerRef | None:
    """Return a PcbLayerRef for a token, or None for synthetic layers.

    Raises ValueError for unknown tokens. Covers both legacy and V7 layers.
    """
    normalized = _normalize_layer_token(token)
    if normalized in PCB_SVG_SPECIAL_LAYERS:
        return None
    return resolve_pcb_layer_ref(normalized)


def pcb_svg_physical_layer_from_token(token: str) -> PcbLayer | None:
    """Return a legacy physical PcbLayer for a token, or None for
    synthetic layers and V7-only layers with no legacy equivalent."""
    ref = pcb_svg_layer_ref_from_token(token)
    return None if ref is None else ref.legacy_layer


def default_pcb_svg_styles() -> dict[str, dict[str, object]]:
    """Copy the TypeSpec-authored default style table."""
    return cast(dict[str, dict[str, object]], config_default("global", "styles"))


def merge_pcb_svg_styles(
    base: dict[str, dict[str, object]],
    override: Mapping[str, object] | None,
) -> dict[str, dict[str, object]]:
    """Merge a runtime style table while preserving default style keys."""
    merged = {name: dict(base.get(name, {})) for name in _STYLE_ORDER}
    # Styles are extensible; keep every supplied group through view resolution.
    merged.update({name: dict(style) for name, style in base.items()})
    if override:
        for name, raw_style in override.items():
            if not isinstance(raw_style, dict):
                raise ValueError(f"pcb-svg style '{name}' must be an object")
            target = merged.setdefault(str(name), {})
            target.update(raw_style)
    return merged


def _coerce_object_mapping(
    value: object, *, field_name: str
) -> dict[str, object] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise ValueError(f"pcb-svg config field '{field_name}' must be an object")
    return {str(key): item for key, item in value.items()}


@dataclass(slots=True)
class PcbSvgCanvasConfig:
    """Canvas normalization policy for PCB SVG viewBox coordinates."""

    bounds: str = cast(str, config_default("global", "canvas", "bounds"))
    margin_mm: float = cast(float, config_default("global", "canvas", "margin_mm"))

    @classmethod
    def from_dict(cls, data: dict[str, object] | None) -> "PcbSvgCanvasConfig":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError("pcb-svg config field 'global.canvas' must be an object")
        default = cls()
        bounds = (
            str(data.get("bounds", default.bounds) or default.bounds).strip().lower()
        )
        aliases = {
            "board": "board_outline",
            "outline": "board_outline",
            "board_profile": "board_outline",
            "legacy": "all_geometry",
            "all": "all_geometry",
            "rendered_view": "all_geometry",
            "rendered_geometry": "all_geometry",
        }
        bounds = aliases.get(bounds, bounds)
        if bounds not in PCB_SVG_CANVAS_BOUNDS_MODES:
            raise ValueError(
                "pcb-svg config field 'global.canvas.bounds' must be "
                "'board_outline' or 'all_geometry'"
            )
        return cls(
            bounds=bounds,
            margin_mm=_coerce_nonnegative_float(
                data.get("margin_mm"),
                default.margin_mm,
                field_name="global.canvas.margin_mm",
            ),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "bounds": self.bounds,
            "margin_mm": self.margin_mm,
        }


@dataclass(slots=True)
class PcbSvgGlobalConfig:
    """Global PCB SVG options applied to layer outputs and views."""

    pcbdoc: str | None = cast(str | None, config_default("global", "pcbdoc"))
    canvas: PcbSvgCanvasConfig = field(default_factory=PcbSvgCanvasConfig)
    include_metadata: bool = cast(bool, config_default("global", "include_metadata"))
    show_empty_layers: bool = cast(bool, config_default("global", "show_empty_layers"))
    clip_to_outline: bool = cast(bool, config_default("global", "clip_to_outline"))
    clip_holes_from_copper: bool = cast(
        bool, config_default("global", "clip_holes_from_copper")
    )
    mirror_bottom_view: bool = cast(
        bool, config_default("global", "mirror_bottom_view")
    )
    svg_scale: float = cast(float, config_default("global", "svg_scale"))
    clean_output: bool = cast(bool, config_default("global", "clean_output"))
    styles: dict[str, dict[str, object]] = field(default_factory=default_pcb_svg_styles)

    @classmethod
    def from_dict(cls, data: dict[str, object] | None) -> "PcbSvgGlobalConfig":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError("pcb-svg config field 'global' must be an object")
        default = cls()
        return cls(
            pcbdoc=_coerce_optional_str(data.get("pcbdoc")),
            canvas=PcbSvgCanvasConfig.from_dict(
                _coerce_object_mapping(data.get("canvas"), field_name="global.canvas")
            ),
            include_metadata=_coerce_bool(
                data.get("include_metadata"), default.include_metadata
            ),
            show_empty_layers=_coerce_bool(
                data.get("show_empty_layers"), default.show_empty_layers
            ),
            clip_to_outline=_coerce_bool(
                data.get("clip_to_outline"), default.clip_to_outline
            ),
            clip_holes_from_copper=_coerce_bool(
                data.get("clip_holes_from_copper"), default.clip_holes_from_copper
            ),
            mirror_bottom_view=_coerce_bool(
                data.get("mirror_bottom_view"), default.mirror_bottom_view
            ),
            svg_scale=_coerce_float(data.get("svg_scale"), default.svg_scale),
            clean_output=_coerce_bool(data.get("clean_output"), default.clean_output),
            styles=merge_pcb_svg_styles(
                default.styles,
                _coerce_object_mapping(data.get("styles"), field_name="global.styles"),
            ),
        )

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "canvas": self.canvas.to_dict(),
            "include_metadata": self.include_metadata,
            "show_empty_layers": self.show_empty_layers,
            "clip_to_outline": self.clip_to_outline,
            "clip_holes_from_copper": self.clip_holes_from_copper,
            "mirror_bottom_view": self.mirror_bottom_view,
            "svg_scale": self.svg_scale,
            "clean_output": self.clean_output,
            "styles": self.styles,
        }
        if self.pcbdoc is not None:
            result["pcbdoc"] = self.pcbdoc
        return result


@dataclass(slots=True)
class PcbSvgViewConfig:
    """One explicit composed PCB SVG view."""

    name: str
    enabled: bool = cast(bool, config_default("view", "enabled"))
    group_id: str | None = cast(str | None, config_default("view", "group_id"))
    output_svg: str | None = cast(str | None, config_default("view", "output_svg"))
    layers: list[str] = field(
        default_factory=lambda: cast(list[str], config_default("view", "layers"))
    )
    mirror: bool | None = cast(bool | None, config_default("view", "mirror"))
    assembly_hlr_mode: str = cast(str, config_default("view", "assembly_hlr_mode"))
    styles: dict[str, dict[str, object]] = field(
        default_factory=lambda: cast(
            dict[str, dict[str, object]], config_default("view", "styles")
        )
    )
    description: str | None = cast(str | None, config_default("view", "description"))

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "PcbSvgViewConfig":
        if not isinstance(data, dict):
            raise ValueError("Each item in pcb-svg config 'views' must be an object")
        name = _coerce_optional_str(data.get("name"))
        if not name:
            raise ValueError("Each pcb-svg view must include a non-empty 'name'")
        default = cls(name=name)
        mode = str(
            data.get("assembly_hlr_mode", default.assembly_hlr_mode)
            or default.assembly_hlr_mode
        ).lower()
        aliases = {
            "detailed": "detail",
            "simple": "outline",
            "silhouette": "outline",
            "profile": "outline",
            "bounding-box": "bounding_box",
            "bbox": "bounding_box",
            "box": "bounding_box",
            "off": "none",
        }
        mode = aliases.get(mode, mode)
        if mode not in {"outline", "detail", "bounding_box", "none"}:
            raise ValueError(
                f"Unsupported assembly_hlr_mode {mode!r} for pcb-svg view {name!r}"
            )
        styles = (
            _coerce_object_mapping(
                data.get("styles"),
                field_name=f"views.{name}.styles",
            )
            or {}
        )
        return cls(
            name=name,
            enabled=_coerce_bool(data.get("enabled"), default.enabled),
            group_id=_coerce_optional_str(data.get("group_id")),
            output_svg=_coerce_optional_str(data.get("output_svg")),
            layers=_coerce_str_list(
                data.get("layers", default.layers), field_name=f"views.{name}.layers"
            ),
            mirror=(
                None
                if data.get("mirror") is None
                else _coerce_bool(data.get("mirror"), False)
            ),
            assembly_hlr_mode=mode,
            styles=merge_pcb_svg_styles({}, styles),
            description=_coerce_optional_str(data.get("description")),
        )

    def resolved_group_id(self) -> str:
        return self.group_id or f"pcb-svg-view-{self.name.replace('_', '-')}"

    def resolved_output_svg(self) -> str:
        return self.output_svg or f"views/{{board}}__{self.name}.svg"

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "name": self.name,
            "enabled": self.enabled,
            "group_id": self.resolved_group_id(),
            "output_svg": self.resolved_output_svg(),
            "layers": list(self.layers),
            "assembly_hlr_mode": self.assembly_hlr_mode,
        }
        if self.mirror is not None:
            result["mirror"] = self.mirror
        if self.styles:
            result["styles"] = self.styles
        if self.description:
            result["description"] = self.description
        return result


@dataclass(slots=True)
class PcbSvgAssemblyConfig:
    """Component assembly projection defaults for PCB SVG virtual layers."""

    default_projection: str = cast(
        str, config_default("assembly", "default_projection")
    )
    dnp_projection: str = cast(str, config_default("assembly", "dnp_projection"))
    designator_color: str = cast(str, config_default("assembly", "designator_color"))
    dnp_designator_color: str = cast(
        str, config_default("assembly", "dnp_designator_color")
    )
    hide_silkscreen_designators: bool = cast(
        bool, config_default("assembly", "hide_silkscreen_designators")
    )
    exclude_kinds: list[str] = field(
        default_factory=lambda: cast(
            list[str], config_default("assembly", "exclude_kinds")
        )
    )
    exclude_designator_prefixes: list[str] = field(
        default_factory=lambda: cast(
            list[str], config_default("assembly", "exclude_designator_prefixes")
        )
    )
    outline_parameter: str = cast(str, config_default("assembly", "outline_parameter"))
    designator_parameter: str = cast(
        str, config_default("assembly", "designator_parameter")
    )
    pin1_parameter: str = cast(str, config_default("assembly", "pin1_parameter"))

    @classmethod
    def from_dict(cls, data: dict[str, object] | None) -> "PcbSvgAssemblyConfig":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError("pcb-svg config field 'assembly' must be an object")
        default = cls()
        return cls(
            default_projection=_coerce_projection_mode(
                data.get("default_projection"),
                default.default_projection,
                field_name="assembly.default_projection",
            ),
            dnp_projection=_coerce_projection_mode(
                data.get("dnp_projection"),
                default.dnp_projection,
                field_name="assembly.dnp_projection",
            ),
            designator_color=str(
                data.get("designator_color", default.designator_color)
                or default.designator_color
            ),
            dnp_designator_color=str(
                data.get("dnp_designator_color", default.dnp_designator_color)
                or default.dnp_designator_color
            ),
            hide_silkscreen_designators=_coerce_bool(
                data.get("hide_silkscreen_designators"),
                default.hide_silkscreen_designators,
            ),
            exclude_kinds=[
                item.strip().lower()
                for item in _coerce_raw_str_list(
                    data.get("exclude_kinds"),
                    default.exclude_kinds,
                    field_name="assembly.exclude_kinds",
                )
                if item.strip()
            ],
            exclude_designator_prefixes=[
                item.strip().upper()
                for item in _coerce_raw_str_list(
                    data.get("exclude_designator_prefixes"),
                    default.exclude_designator_prefixes,
                    field_name="assembly.exclude_designator_prefixes",
                )
                if item.strip()
            ],
            outline_parameter=str(
                data.get("outline_parameter", default.outline_parameter)
                or default.outline_parameter
            ),
            designator_parameter=str(
                data.get("designator_parameter", default.designator_parameter)
                or default.designator_parameter
            ),
            pin1_parameter=str(
                data.get("pin1_parameter", default.pin1_parameter)
                or default.pin1_parameter
            ),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "default_projection": self.default_projection,
            "dnp_projection": self.dnp_projection,
            "designator_color": self.designator_color,
            "dnp_designator_color": self.dnp_designator_color,
            "hide_silkscreen_designators": self.hide_silkscreen_designators,
            "exclude_kinds": list(self.exclude_kinds),
            "exclude_designator_prefixes": list(self.exclude_designator_prefixes),
            "outline_parameter": self.outline_parameter,
            "designator_parameter": self.designator_parameter,
            "pin1_parameter": self.pin1_parameter,
        }


@dataclass(slots=True)
class PcbSvgDnpConfig:
    """DNP projection and hatching defaults for PCB SVG component overlays."""

    color: str = cast(str, config_default("dnp", "color"))
    hatch: bool = cast(bool, config_default("dnp", "hatch"))
    hatch_spacing_mm: float = cast(float, config_default("dnp", "hatch_spacing_mm"))
    hatch_angle_deg: float = cast(float, config_default("dnp", "hatch_angle_deg"))
    hatch_line_width_mm: float = cast(
        float, config_default("dnp", "hatch_line_width_mm")
    )

    @classmethod
    def from_dict(cls, data: dict[str, object] | None) -> "PcbSvgDnpConfig":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError("pcb-svg config field 'dnp' must be an object")
        default = cls()
        return cls(
            color=str(data.get("color", default.color) or default.color),
            hatch=_coerce_bool(data.get("hatch"), default.hatch),
            hatch_spacing_mm=_coerce_float(
                data.get("hatch_spacing_mm"),
                default.hatch_spacing_mm,
            ),
            hatch_angle_deg=_coerce_float(
                data.get("hatch_angle_deg"),
                default.hatch_angle_deg,
            ),
            hatch_line_width_mm=_coerce_float(
                data.get("hatch_line_width_mm"),
                default.hatch_line_width_mm,
            ),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "color": self.color,
            "hatch": self.hatch,
            "hatch_spacing_mm": self.hatch_spacing_mm,
            "hatch_angle_deg": self.hatch_angle_deg,
            "hatch_line_width_mm": self.hatch_line_width_mm,
        }


@dataclass(slots=True)
class PcbSvgDiodeConfig:
    """Diode detection and cathode-marker defaults for PCB SVG overlays."""

    enabled: bool = cast(bool, config_default("diodes", "enabled"))
    line_art: bool = cast(bool, config_default("diodes", "line_art"))
    marker_color: str = cast(str, config_default("diodes", "marker_color"))
    numeric_cathode_pad: str = cast(
        str, config_default("diodes", "numeric_cathode_pad")
    )
    cathode_pad_names: list[str] = field(
        default_factory=lambda: cast(
            list[str], config_default("diodes", "cathode_pad_names")
        )
    )
    designator_prefixes: list[str] = field(
        default_factory=lambda: cast(
            list[str], config_default("diodes", "designator_prefixes")
        )
    )
    parameter_terms: list[str] = field(
        default_factory=lambda: cast(
            list[str], config_default("diodes", "parameter_terms")
        )
    )
    color_mode: str = cast(str, config_default("diodes", "color_mode"))
    cathode_parameter: str = cast(str, config_default("diodes", "cathode_parameter"))
    anode_parameter: str = cast(str, config_default("diodes", "anode_parameter"))
    type_parameter: str = cast(str, config_default("diodes", "type_parameter"))
    color_parameter: str = cast(str, config_default("diodes", "color_parameter"))

    @classmethod
    def from_dict(cls, data: dict[str, object] | None) -> "PcbSvgDiodeConfig":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError("pcb-svg config field 'diodes' must be an object")
        default = cls()
        raw_mode = str(data.get("color_mode") or default.color_mode).strip().lower()
        if raw_mode not in {"monochrome", "shaded"}:
            raise ValueError(
                "pcb-svg config field 'diodes.color_mode' must be 'monochrome' or 'shaded'"
            )
        return cls(
            enabled=_coerce_bool(data.get("enabled"), default.enabled),
            line_art=_coerce_bool(data.get("line_art"), default.line_art),
            marker_color=str(
                data.get("marker_color", default.marker_color) or default.marker_color
            ),
            numeric_cathode_pad=str(
                data.get(
                    "default_cathode_pad",
                    data.get("numeric_cathode_pad", default.numeric_cathode_pad),
                )
                or default.numeric_cathode_pad
            ),
            cathode_pad_names=_coerce_raw_str_list(
                data.get("cathode_pad_names"),
                default.cathode_pad_names,
                field_name="diodes.cathode_pad_names",
            ),
            designator_prefixes=_coerce_raw_str_list(
                data.get("designator_prefixes"),
                default.designator_prefixes,
                field_name="diodes.designator_prefixes",
            ),
            parameter_terms=_coerce_raw_str_list(
                data.get("keywords", data.get("parameter_terms")),
                default.parameter_terms,
                field_name="diodes.parameter_terms",
            ),
            color_mode=raw_mode,
            cathode_parameter=str(
                data.get("cathode_parameter", default.cathode_parameter)
                or default.cathode_parameter
            ),
            anode_parameter=str(
                data.get("anode_parameter", default.anode_parameter)
                or default.anode_parameter
            ),
            type_parameter=str(
                data.get("type_parameter", default.type_parameter)
                or default.type_parameter
            ),
            color_parameter=str(
                data.get("color_parameter", default.color_parameter)
                or default.color_parameter
            ),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "line_art": self.line_art,
            "marker_color": self.marker_color,
            "numeric_cathode_pad": self.numeric_cathode_pad,
            "cathode_pad_names": list(self.cathode_pad_names),
            "designator_prefixes": list(self.designator_prefixes),
            "parameter_terms": list(self.parameter_terms),
            "color_mode": self.color_mode,
            "cathode_parameter": self.cathode_parameter,
            "anode_parameter": self.anode_parameter,
            "type_parameter": self.type_parameter,
            "color_parameter": self.color_parameter,
        }


@dataclass(slots=True)
class PcbSvgPin1Config:
    """Pin-1 and polarity overlay behavior defaults."""

    exclude_designator_prefixes: list[str] = field(
        default_factory=lambda: cast(
            list[str], config_default("pin1", "exclude_designator_prefixes")
        )
    )
    exclude_two_pin_prefixes: list[str] = field(default_factory=lambda: ["X", "Y"])
    diode_ak_labels: bool = cast(bool, config_default("pin1", "diode_ak_labels"))
    style: str = "dot"
    knockout: bool = False
    grid_pad_fill: bool = True
    pad_parameter: str = "PIN1_PAD"
    positive_parameter: str = "POSITIVE_PAD"
    negative_parameter: str = "NEGATIVE_PAD"
    dot_diameter_mm: float | None = None
    min_dot_diameter_mm: float | None = None
    max_dot_diameter_mm: float | None = None
    cap_polarity_labels: bool = True
    inductor_polarity_markers: bool = True
    label_orientation: str | None = None
    color_mode: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, object] | None) -> "PcbSvgPin1Config":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError("pcb-svg config field 'pin1' must be an object")
        default = cls()
        prefixes = _coerce_raw_str_list(
            data.get("exclude_designator_prefixes"),
            default.exclude_designator_prefixes,
            field_name="pin1.exclude_designator_prefixes",
        )
        two_pin_prefixes = _coerce_raw_str_list(
            data.get("exclude_two_pin_prefixes"),
            default.exclude_two_pin_prefixes,
            field_name="pin1.exclude_two_pin_prefixes",
        )
        raw_ak = data.get("diode_ak_labels")
        if raw_ak is None:
            diode_ak_labels = default.diode_ak_labels
        elif isinstance(raw_ak, bool):
            diode_ak_labels = raw_ak
        else:
            raise ValueError(
                "pcb-svg config field 'pin1.diode_ak_labels' must be a boolean"
            )
        raw_style = str(data.get("style") or default.style).strip().lower()
        if raw_style not in {"dot", "square", "pad", "pin_label"}:
            raise ValueError(
                "pcb-svg config field 'pin1.style' must be 'dot', 'square', 'pad', or 'pin_label'"
            )
        raw_label_orientation = _coerce_optional_str(data.get("label_orientation"))
        if raw_label_orientation is not None:
            raw_label_orientation = raw_label_orientation.lower()
            if raw_label_orientation not in {"pad", "orthogonal", "upright"}:
                raise ValueError(
                    "pcb-svg config field 'pin1.label_orientation' must be 'pad', 'orthogonal', or 'upright'"
                )
        raw_color_mode = _coerce_optional_str(data.get("color_mode"))
        if raw_color_mode is not None:
            raw_color_mode = raw_color_mode.lower()
            if raw_color_mode not in {"monochrome", "shaded"}:
                raise ValueError(
                    "pcb-svg config field 'pin1.color_mode' must be 'monochrome' or 'shaded'"
                )
        return cls(
            exclude_designator_prefixes=[
                prefix.upper() for prefix in prefixes if prefix.strip()
            ],
            exclude_two_pin_prefixes=[
                prefix.upper() for prefix in two_pin_prefixes if prefix.strip()
            ],
            diode_ak_labels=diode_ak_labels,
            style=raw_style,
            knockout=_coerce_bool(data.get("knockout"), default.knockout),
            grid_pad_fill=_coerce_bool(
                data.get("grid_pad_fill"), default.grid_pad_fill
            ),
            pad_parameter=str(
                data.get("pad_parameter", default.pad_parameter)
                or default.pad_parameter
            ),
            positive_parameter=str(
                data.get("positive_parameter", default.positive_parameter)
                or default.positive_parameter
            ),
            negative_parameter=str(
                data.get("negative_parameter", default.negative_parameter)
                or default.negative_parameter
            ),
            dot_diameter_mm=(
                None
                if data.get("dot_diameter_mm") is None
                else _coerce_nonnegative_float(
                    data.get("dot_diameter_mm"),
                    0.55,
                    field_name="pin1.dot_diameter_mm",
                )
            ),
            min_dot_diameter_mm=(
                None
                if data.get("min_dot_diameter_mm") is None
                else _coerce_nonnegative_float(
                    data.get("min_dot_diameter_mm"),
                    0.25,
                    field_name="pin1.min_dot_diameter_mm",
                )
            ),
            max_dot_diameter_mm=(
                None
                if data.get("max_dot_diameter_mm") is None
                else _coerce_nonnegative_float(
                    data.get("max_dot_diameter_mm"),
                    0.90,
                    field_name="pin1.max_dot_diameter_mm",
                )
            ),
            cap_polarity_labels=_coerce_bool(
                data.get("cap_polarity_labels"), default.cap_polarity_labels
            ),
            inductor_polarity_markers=_coerce_bool(
                data.get("inductor_polarity_markers"), default.inductor_polarity_markers
            ),
            label_orientation=raw_label_orientation,
            color_mode=raw_color_mode,
        )

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "exclude_designator_prefixes": list(self.exclude_designator_prefixes),
            "diode_ak_labels": self.diode_ak_labels,
        }
        default = type(self)()
        if self.exclude_two_pin_prefixes != default.exclude_two_pin_prefixes:
            result["exclude_two_pin_prefixes"] = list(self.exclude_two_pin_prefixes)
        if self.style != default.style:
            result["style"] = self.style
        if self.knockout != default.knockout:
            result["knockout"] = self.knockout
        if self.grid_pad_fill != default.grid_pad_fill:
            result["grid_pad_fill"] = self.grid_pad_fill
        if self.pad_parameter != default.pad_parameter:
            result["pad_parameter"] = self.pad_parameter
        if self.positive_parameter != default.positive_parameter:
            result["positive_parameter"] = self.positive_parameter
        if self.negative_parameter != default.negative_parameter:
            result["negative_parameter"] = self.negative_parameter
        if self.dot_diameter_mm is not None:
            result["dot_diameter_mm"] = self.dot_diameter_mm
        if self.min_dot_diameter_mm is not None:
            result["min_dot_diameter_mm"] = self.min_dot_diameter_mm
        if self.max_dot_diameter_mm is not None:
            result["max_dot_diameter_mm"] = self.max_dot_diameter_mm
        if self.cap_polarity_labels != default.cap_polarity_labels:
            result["cap_polarity_labels"] = self.cap_polarity_labels
        if self.inductor_polarity_markers != default.inductor_polarity_markers:
            result["inductor_polarity_markers"] = self.inductor_polarity_markers
        if self.label_orientation is not None:
            result["label_orientation"] = self.label_orientation
        if self.color_mode is not None:
            result["color_mode"] = self.color_mode
        return result


@dataclass(slots=True)
class PcbSvgCapacitorConfig:
    """Capacitor virtual layer defaults for PCB SVG overlays."""

    enabled: bool = True
    positive_parameter: str = "POSITIVE_PAD"
    negative_parameter: str = "NEGATIVE_PAD"
    type_parameter: str = "CAPACITOR_TYPE"
    color_parameter: str = "CAPACITOR_COLOR"
    default_positive_pad: str = "1"
    include_non_polarized: bool = False
    show_plus_sign: bool = True
    color_mode: str = "shaded"
    designator_prefixes: list[str] = field(default_factory=lambda: ["C"])
    keywords: list[str] = field(
        default_factory=lambda: [
            "capacitor",
            "tantalum",
            "tant",
            "electrolytic",
            "elec",
            "supercap",
            "polymer",
        ]
    )

    @classmethod
    def from_dict(cls, data: dict[str, object] | None) -> "PcbSvgCapacitorConfig":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError("pcb-svg config field 'capacitors' must be an object")
        default = cls()
        raw_mode = str(data.get("color_mode") or default.color_mode).strip().lower()
        if raw_mode not in {"monochrome", "shaded"}:
            raise ValueError(
                "pcb-svg config field 'capacitors.color_mode' must be 'monochrome' or 'shaded'"
            )
        return cls(
            enabled=_coerce_bool(data.get("enabled"), default.enabled),
            positive_parameter=str(
                data.get("positive_parameter", default.positive_parameter)
                or default.positive_parameter
            ),
            negative_parameter=str(
                data.get("negative_parameter", default.negative_parameter)
                or default.negative_parameter
            ),
            type_parameter=str(
                data.get("type_parameter", default.type_parameter)
                or default.type_parameter
            ),
            color_parameter=str(
                data.get("color_parameter", default.color_parameter)
                or default.color_parameter
            ),
            default_positive_pad=str(
                data.get("default_positive_pad", default.default_positive_pad)
                or default.default_positive_pad
            ),
            include_non_polarized=_coerce_bool(
                data.get("include_non_polarized"), default.include_non_polarized
            ),
            show_plus_sign=_coerce_bool(
                data.get("show_plus_sign"), default.show_plus_sign
            ),
            color_mode=raw_mode,
            designator_prefixes=_coerce_raw_str_list(
                data.get("designator_prefixes"),
                default.designator_prefixes,
                field_name="capacitors.designator_prefixes",
            ),
            keywords=_coerce_raw_str_list(
                data.get("keywords"),
                default.keywords,
                field_name="capacitors.keywords",
            ),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "positive_parameter": self.positive_parameter,
            "negative_parameter": self.negative_parameter,
            "type_parameter": self.type_parameter,
            "color_parameter": self.color_parameter,
            "default_positive_pad": self.default_positive_pad,
            "include_non_polarized": self.include_non_polarized,
            "show_plus_sign": self.show_plus_sign,
            "color_mode": self.color_mode,
            "designator_prefixes": list(self.designator_prefixes),
            "keywords": list(self.keywords),
        }


@dataclass(slots=True)
class PcbSvgInductorConfig:
    """Inductor virtual layer defaults for PCB SVG overlays."""

    enabled: bool = True
    polarity_parameter: str = "INDUCTOR_POLARITY_PAD"
    pin1_fallback_parameter: str = "PIN1_PAD"
    type_parameter: str = "INDUCTOR_TYPE"
    color_parameter: str = "INDUCTOR_COLOR"
    include_non_polarized: bool = False
    color_mode: str = "shaded"
    designator_prefixes: list[str] = field(default_factory=lambda: ["L", "FB", "IND"])
    keywords: list[str] = field(
        default_factory=lambda: ["inductor", "choke", "ferrite", "coil"]
    )

    @classmethod
    def from_dict(cls, data: dict[str, object] | None) -> "PcbSvgInductorConfig":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError("pcb-svg config field 'inductors' must be an object")
        default = cls()
        raw_mode = str(data.get("color_mode") or default.color_mode).strip().lower()
        if raw_mode not in {"monochrome", "shaded"}:
            raise ValueError(
                "pcb-svg config field 'inductors.color_mode' must be 'monochrome' or 'shaded'"
            )
        return cls(
            enabled=_coerce_bool(data.get("enabled"), default.enabled),
            polarity_parameter=str(
                data.get("polarity_parameter", default.polarity_parameter)
                or default.polarity_parameter
            ),
            pin1_fallback_parameter=str(
                data.get("pin1_fallback_parameter", default.pin1_fallback_parameter)
                or default.pin1_fallback_parameter
            ),
            type_parameter=str(
                data.get("type_parameter", default.type_parameter)
                or default.type_parameter
            ),
            color_parameter=str(
                data.get("color_parameter", default.color_parameter)
                or default.color_parameter
            ),
            include_non_polarized=_coerce_bool(
                data.get("include_non_polarized"), default.include_non_polarized
            ),
            color_mode=raw_mode,
            designator_prefixes=_coerce_raw_str_list(
                data.get("designator_prefixes"),
                default.designator_prefixes,
                field_name="inductors.designator_prefixes",
            ),
            keywords=_coerce_raw_str_list(
                data.get("keywords"),
                default.keywords,
                field_name="inductors.keywords",
            ),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "polarity_parameter": self.polarity_parameter,
            "pin1_fallback_parameter": self.pin1_fallback_parameter,
            "type_parameter": self.type_parameter,
            "color_parameter": self.color_parameter,
            "include_non_polarized": self.include_non_polarized,
            "color_mode": self.color_mode,
            "designator_prefixes": list(self.designator_prefixes),
            "keywords": list(self.keywords),
        }


@dataclass(slots=True)
class PcbSvgResistorConfig:
    """Resistor virtual layer defaults for PCB SVG overlays."""

    enabled: bool = True
    style: str = "zigzag"
    style_parameter: str = "RESISTOR_STYLE"
    color_parameter: str = "RESISTOR_COLOR"
    color_mode: str = "shaded"
    designator_prefixes: list[str] = field(default_factory=lambda: ["R"])
    keywords: list[str] = field(
        default_factory=lambda: [
            "resistor",
            "shunt",
            "thermistor",
            "ntc",
            "ptc",
            "varistor",
        ]
    )

    @classmethod
    def from_dict(cls, data: dict[str, object] | None) -> "PcbSvgResistorConfig":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError("pcb-svg config field 'resistors' must be an object")
        default = cls()
        raw_style = str(data.get("style") or default.style).strip().lower()
        if raw_style not in {"zigzag", "box"}:
            raise ValueError(
                "pcb-svg config field 'resistors.style' must be 'zigzag' or 'box'"
            )
        raw_mode = str(data.get("color_mode") or default.color_mode).strip().lower()
        if raw_mode not in {"monochrome", "shaded"}:
            raise ValueError(
                "pcb-svg config field 'resistors.color_mode' must be 'monochrome' or 'shaded'"
            )
        return cls(
            enabled=_coerce_bool(data.get("enabled"), default.enabled),
            style=raw_style,
            style_parameter=str(
                data.get("style_parameter", default.style_parameter)
                or default.style_parameter
            ),
            color_parameter=str(
                data.get("color_parameter", default.color_parameter)
                or default.color_parameter
            ),
            color_mode=raw_mode,
            designator_prefixes=_coerce_raw_str_list(
                data.get("designator_prefixes"),
                default.designator_prefixes,
                field_name="resistors.designator_prefixes",
            ),
            keywords=_coerce_raw_str_list(
                data.get("keywords"),
                default.keywords,
                field_name="resistors.keywords",
            ),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "style": self.style,
            "style_parameter": self.style_parameter,
            "color_parameter": self.color_parameter,
            "color_mode": self.color_mode,
            "designator_prefixes": list(self.designator_prefixes),
            "keywords": list(self.keywords),
        }


@dataclass(slots=True)
class PcbSvgPadLabelConfig:
    """Pad designator label virtual layer defaults for PCB SVG overlays."""

    enabled: bool = True
    font_mode: str = "stroke"
    stroke_font: str = "sans_serif"
    font_family: str = "Arial"
    font_bold: bool = True
    orientation: str = "pad"
    knockout: bool = False
    fill_ratio: float = 0.70
    min_height_mm: float = 0.06
    max_height_mm: float = 2.0
    skip_empty_designators: bool = True
    skip_mechanical_pads: bool = False
    include_through_hole: bool = True
    color_mode: str = "shaded"

    @classmethod
    def from_dict(cls, data: dict[str, object] | None) -> "PcbSvgPadLabelConfig":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise ValueError("pcb-svg config field 'pad_labels' must be an object")
        default = cls()
        raw_font_mode = str(data.get("font_mode") or default.font_mode).strip().lower()
        if raw_font_mode not in {"stroke", "truetype"}:
            raise ValueError(
                "pcb-svg config field 'pad_labels.font_mode' must be 'stroke' or 'truetype'"
            )
        raw_stroke_font = (
            str(data.get("stroke_font") or default.stroke_font).strip().lower()
        )
        if raw_stroke_font not in {"sans_serif", "serif", "default"}:
            raise ValueError(
                "pcb-svg config field 'pad_labels.stroke_font' must be "
                "'sans_serif', 'serif', or 'default'"
            )
        raw_mode = str(data.get("color_mode") or default.color_mode).strip().lower()
        if raw_mode not in {"monochrome", "shaded"}:
            raise ValueError(
                "pcb-svg config field 'pad_labels.color_mode' must be 'monochrome' or 'shaded'"
            )
        raw_orientation = (
            str(data.get("orientation") or default.orientation).strip().lower()
        )
        if raw_orientation not in {"pad", "orthogonal", "upright"}:
            raise ValueError(
                "pcb-svg config field 'pad_labels.orientation' must be "
                "'pad', 'orthogonal', or 'upright'"
            )
        return cls(
            enabled=_coerce_bool(data.get("enabled"), default.enabled),
            font_mode=raw_font_mode,
            stroke_font=raw_stroke_font,
            font_family=str(
                data.get("font_family", default.font_family) or default.font_family
            ),
            font_bold=_coerce_bool(data.get("font_bold"), default.font_bold),
            orientation=raw_orientation,
            knockout=_coerce_bool(data.get("knockout"), default.knockout),
            fill_ratio=_coerce_nonnegative_float(
                data.get("fill_ratio"),
                default.fill_ratio,
                field_name="pad_labels.fill_ratio",
            ),
            min_height_mm=_coerce_nonnegative_float(
                data.get("min_height_mm"),
                default.min_height_mm,
                field_name="pad_labels.min_height_mm",
            ),
            max_height_mm=_coerce_nonnegative_float(
                data.get("max_height_mm"),
                default.max_height_mm,
                field_name="pad_labels.max_height_mm",
            ),
            skip_empty_designators=_coerce_bool(
                data.get("skip_empty_designators"), default.skip_empty_designators
            ),
            skip_mechanical_pads=_coerce_bool(
                data.get("skip_mechanical_pads"), default.skip_mechanical_pads
            ),
            include_through_hole=_coerce_bool(
                data.get("include_through_hole"), default.include_through_hole
            ),
            color_mode=raw_mode,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "enabled": self.enabled,
            "font_mode": self.font_mode,
            "stroke_font": self.stroke_font,
            "font_family": self.font_family,
            "font_bold": self.font_bold,
            "orientation": self.orientation,
            "knockout": self.knockout,
            "fill_ratio": self.fill_ratio,
            "min_height_mm": self.min_height_mm,
            "max_height_mm": self.max_height_mm,
            "skip_empty_designators": self.skip_empty_designators,
            "skip_mechanical_pads": self.skip_mechanical_pads,
            "include_through_hole": self.include_through_hole,
            "color_mode": self.color_mode,
        }


@dataclass(slots=True)
class PcbSvgComponentOverride:
    """Per-designator PCB SVG virtual assembly override."""

    side: str | None = cast(str | None, config_default("component", "side"))
    projection: str | None = cast(str | None, config_default("component", "projection"))
    assembly_hlr: dict[str, object] = field(
        default_factory=lambda: cast(
            dict[str, object], config_default("component", "assembly_hlr")
        )
    )
    pin1_enabled: bool | None = cast(
        bool | None, config_default("component", "pin1_enabled")
    )
    pin1_pad: str | None = cast(str | None, config_default("component", "pin1_pad"))
    pin1_style: str | None = None
    pin1_knockout: bool | None = None
    pin1_symbol: str | None = None
    positive_pad: str | None = None
    negative_pad: str | None = None
    cathode_pad: str | None = cast(
        str | None, config_default("component", "cathode_pad")
    )
    anode_pad: str | None = cast(str | None, config_default("component", "anode_pad"))
    diode_type: str | None = cast(str | None, config_default("component", "diode_type"))
    diode_color: str | None = cast(
        str | None, config_default("component", "diode_color")
    )
    diode: bool | None = cast(bool | None, config_default("component", "diode"))
    diode_line_art: bool | None = cast(
        bool | None, config_default("component", "diode_line_art")
    )
    capacitor: bool | None = None
    capacitor_polarized: bool | None = None
    capacitor_color: str | None = None
    inductor: bool | None = None
    inductor_polarity_pad: str | None = None
    inductor_polarized: bool | None = None
    inductor_color: str | None = None
    resistor: bool | None = None
    resistor_style: str | None = None
    resistor_color: str | None = None
    show_designator: bool | None = cast(
        bool | None, config_default("component", "show_designator")
    )

    @classmethod
    def from_dict(
        cls,
        data: dict[str, object],
        *,
        designator: str,
    ) -> "PcbSvgComponentOverride":
        if not isinstance(data, dict):
            raise ValueError(
                f"pcb-svg config field 'components.{designator}' must be an object"
            )
        projection = None
        if data.get("projection") is not None:
            projection = _coerce_projection_mode(
                data.get("projection"),
                "detail",
                field_name=f"components.{designator}.projection",
            )
        assembly_hlr_raw = data.get("assembly_hlr")
        assembly_hlr: dict[str, object] = {}
        if assembly_hlr_raw is not None:
            if not isinstance(assembly_hlr_raw, Mapping):
                raise ValueError(
                    f"pcb-svg config field 'components.{designator}.assembly_hlr' "
                    "must be an object"
                )
            assembly_hlr = dict(assembly_hlr_raw)
        raw_pin1_style = _coerce_optional_str(data.get("pin1_style"))
        if raw_pin1_style is not None:
            raw_pin1_style = raw_pin1_style.lower()
            if raw_pin1_style not in {"dot", "square", "pad", "pin_label"}:
                raise ValueError(
                    f"pcb-svg config field 'components.{designator}.pin1_style' "
                    "must be 'dot', 'square', 'pad', or 'pin_label'"
                )
        raw_res_style = _coerce_optional_str(data.get("resistor_style"))
        if raw_res_style is not None:
            raw_res_style = raw_res_style.lower()
            if raw_res_style not in {"zigzag", "box"}:
                raise ValueError(
                    f"pcb-svg config field 'components.{designator}.resistor_style' "
                    "must be 'zigzag' or 'box'"
                )
        return cls(
            side=_coerce_component_side(
                data.get("side"),
                field_name=f"components.{designator}.side",
            ),
            projection=projection,
            assembly_hlr=assembly_hlr,
            pin1_enabled=(
                None
                if data.get("pin1_enabled") is None
                else _coerce_bool(data.get("pin1_enabled"), True)
            ),
            pin1_pad=_coerce_optional_str(data.get("pin1_pad")),
            pin1_style=raw_pin1_style,
            pin1_knockout=(
                None
                if data.get("pin1_knockout") is None
                else _coerce_bool(data.get("pin1_knockout"), False)
            ),
            pin1_symbol=_coerce_optional_str(data.get("pin1_symbol")),
            positive_pad=_coerce_optional_str(data.get("positive_pad")),
            negative_pad=_coerce_optional_str(data.get("negative_pad")),
            cathode_pad=_coerce_optional_str(data.get("cathode_pad")),
            anode_pad=_coerce_optional_str(data.get("anode_pad")),
            diode_type=_coerce_optional_str(data.get("diode_type")),
            diode_color=_coerce_optional_str(data.get("diode_color")),
            diode=(
                None
                if data.get("diode") is None
                else _coerce_bool(data.get("diode"), False)
            ),
            diode_line_art=(
                None
                if data.get("diode_line_art") is None
                else _coerce_bool(data.get("diode_line_art"), False)
            ),
            capacitor=(
                None
                if data.get("capacitor") is None
                else _coerce_bool(data.get("capacitor"), True)
            ),
            capacitor_polarized=(
                None
                if data.get("capacitor_polarized") is None
                else _coerce_bool(data.get("capacitor_polarized"), False)
            ),
            capacitor_color=_coerce_optional_str(data.get("capacitor_color")),
            inductor=(
                None
                if data.get("inductor") is None
                else _coerce_bool(data.get("inductor"), True)
            ),
            inductor_polarity_pad=_coerce_optional_str(
                data.get("inductor_polarity_pad")
            ),
            inductor_polarized=(
                None
                if data.get("inductor_polarized") is None
                else _coerce_bool(data.get("inductor_polarized"), False)
            ),
            inductor_color=_coerce_optional_str(data.get("inductor_color")),
            resistor=(
                None
                if data.get("resistor") is None
                else _coerce_bool(data.get("resistor"), True)
            ),
            resistor_style=raw_res_style,
            resistor_color=_coerce_optional_str(data.get("resistor_color")),
            show_designator=(
                None
                if data.get("show_designator") is None
                else _coerce_bool(data.get("show_designator"), False)
            ),
        )

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {}
        if self.side is not None:
            result["side"] = self.side
        if self.projection is not None:
            result["projection"] = self.projection
        if self.assembly_hlr:
            result["assembly_hlr"] = dict(self.assembly_hlr)
        if self.pin1_enabled is not None:
            result["pin1_enabled"] = self.pin1_enabled
        if self.pin1_pad is not None:
            result["pin1_pad"] = self.pin1_pad
        if self.pin1_style is not None:
            result["pin1_style"] = self.pin1_style
        if self.pin1_knockout is not None:
            result["pin1_knockout"] = self.pin1_knockout
        if self.pin1_symbol is not None:
            result["pin1_symbol"] = self.pin1_symbol
        if self.positive_pad is not None:
            result["positive_pad"] = self.positive_pad
        if self.negative_pad is not None:
            result["negative_pad"] = self.negative_pad
        if self.cathode_pad is not None:
            result["cathode_pad"] = self.cathode_pad
        if self.anode_pad is not None:
            result["anode_pad"] = self.anode_pad
        if self.diode_type is not None:
            result["diode_type"] = self.diode_type
        if self.diode_color is not None:
            result["diode_color"] = self.diode_color
        if self.diode is not None:
            result["diode"] = self.diode
        if self.diode_line_art is not None:
            result["diode_line_art"] = self.diode_line_art
        if self.capacitor is not None:
            result["capacitor"] = self.capacitor
        if self.capacitor_polarized is not None:
            result["capacitor_polarized"] = self.capacitor_polarized
        if self.capacitor_color is not None:
            result["capacitor_color"] = self.capacitor_color
        if self.inductor is not None:
            result["inductor"] = self.inductor
        if self.inductor_polarity_pad is not None:
            result["inductor_polarity_pad"] = self.inductor_polarity_pad
        if self.inductor_polarized is not None:
            result["inductor_polarized"] = self.inductor_polarized
        if self.inductor_color is not None:
            result["inductor_color"] = self.inductor_color
        if self.resistor is not None:
            result["resistor"] = self.resistor
        if self.resistor_style is not None:
            result["resistor_style"] = self.resistor_style
        if self.resistor_color is not None:
            result["resistor_color"] = self.resistor_color
        if self.show_designator is not None:
            result["show_designator"] = self.show_designator
        return result


def _default_layer_outputs() -> dict[str, object]:
    return cast(dict[str, object], config_default("layer_outputs"))


def _normalize_layer_outputs(data: dict[str, object] | None) -> dict[str, object]:
    defaults = _default_layer_outputs()
    merged = dict(defaults)
    if data is None:
        return merged
    if not isinstance(data, dict):
        raise ValueError("pcb-svg config field 'layer_outputs' must be an object")
    merged.update(data)
    merged["enabled"] = _coerce_bool(merged.get("enabled"), bool(defaults["enabled"]))
    layers = merged.get("layers", defaults["layers"])
    if isinstance(layers, str) and layers.strip().lower() == "auto":
        merged["layers"] = "auto"
    else:
        merged["layers"] = _coerce_str_list(layers, field_name="layer_outputs.layers")
    merged["include_special_layers"] = _coerce_str_list(
        merged.get("include_special_layers"),
        field_name="layer_outputs.include_special_layers",
    )
    merged["output_dir"] = str(merged.get("output_dir") or defaults["output_dir"])
    return merged


def _normalize_component_overrides(
    data: dict[str, object] | None,
) -> dict[str, PcbSvgComponentOverride]:
    if data is None:
        return {}
    result: dict[str, PcbSvgComponentOverride] = {}
    for raw_designator, raw_override in data.items():
        designator = str(raw_designator).strip()
        if not designator:
            raise ValueError(
                "pcb-svg config field 'components' has an empty designator"
            )
        if not isinstance(raw_override, dict):
            raise ValueError(
                f"pcb-svg config field 'components.{designator}' must be an object"
            )
        result[designator] = PcbSvgComponentOverride.from_dict(
            raw_override,
            designator=designator,
        )
    return result


def _default_pcb_svg_views() -> list[PcbSvgViewConfig]:
    return [
        PcbSvgViewConfig.from_dict(view)
        for view in cast(list[dict[str, object]], config_default("views"))
    ]


@dataclass(slots=True)
class PcbSvgConfig:
    """Neutral resolved runtime configuration for PCB SVG rendering."""

    schema: str = PCB_SVG_CONFIG_SCHEMA
    global_options: PcbSvgGlobalConfig = field(default_factory=PcbSvgGlobalConfig)
    assembly: PcbSvgAssemblyConfig = field(default_factory=PcbSvgAssemblyConfig)
    dnp: PcbSvgDnpConfig = field(default_factory=PcbSvgDnpConfig)
    diodes: PcbSvgDiodeConfig = field(default_factory=PcbSvgDiodeConfig)
    pin1: PcbSvgPin1Config = field(default_factory=PcbSvgPin1Config)
    capacitors: PcbSvgCapacitorConfig = field(default_factory=PcbSvgCapacitorConfig)
    inductors: PcbSvgInductorConfig = field(default_factory=PcbSvgInductorConfig)
    resistors: PcbSvgResistorConfig = field(default_factory=PcbSvgResistorConfig)
    pad_labels: PcbSvgPadLabelConfig = field(default_factory=PcbSvgPadLabelConfig)
    components: dict[str, PcbSvgComponentOverride] = field(default_factory=dict)
    virtual_layers: dict[str, object] | None = None
    layer_outputs: dict[str, object] = field(default_factory=_default_layer_outputs)
    views: list[PcbSvgViewConfig] = field(default_factory=_default_pcb_svg_views)
    inherited_virtual_layers: dict[str, object] | None = field(
        default=None, repr=False, compare=False
    )
    inherited_virtual_layers_source: Path | None = field(
        default=None, repr=False, compare=False
    )
    authored_raw: dict[str, object] = field(
        default_factory=dict, repr=False, compare=False
    )

    @classmethod
    def default(cls) -> "PcbSvgConfig":
        return cls()

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "PcbSvgConfig":
        if not isinstance(data, dict):
            raise ValueError("pcb-svg config root must be a JSON object")
        source_schema = str(data.get("schema") or PCB_SVG_CONFIG_SCHEMA)
        if source_schema not in {PCB_SVG_CONFIG_SCHEMA, *PCB_SVG_CONFIG_LEGACY_SCHEMAS}:
            raise ValueError(
                f"Unsupported pcb-svg config schema: {source_schema!r}; "
                f"expected {PCB_SVG_CONFIG_SCHEMA!r} or an additive predecessor"
            )
        raw_views = data.get("views")
        if raw_views is None:
            views = _default_pcb_svg_views()
        else:
            if not isinstance(raw_views, list):
                raise ValueError("pcb-svg config field 'views' must be an array")
            views = [PcbSvgViewConfig.from_dict(item) for item in raw_views]
        return cls(
            # Resolved/written configs use the current discriminator. Authored
            # A0 files are accepted without being rewritten during ordinary use.
            schema=PCB_SVG_CONFIG_SCHEMA,
            global_options=PcbSvgGlobalConfig.from_dict(
                _coerce_object_mapping(data.get("global"), field_name="global")
            ),
            assembly=PcbSvgAssemblyConfig.from_dict(
                _coerce_object_mapping(data.get("assembly"), field_name="assembly")
            ),
            dnp=PcbSvgDnpConfig.from_dict(
                _coerce_object_mapping(data.get("dnp"), field_name="dnp")
            ),
            diodes=PcbSvgDiodeConfig.from_dict(
                _coerce_object_mapping(data.get("diodes"), field_name="diodes")
            ),
            pin1=PcbSvgPin1Config.from_dict(
                _coerce_object_mapping(data.get("pin1"), field_name="pin1")
            ),
            capacitors=PcbSvgCapacitorConfig.from_dict(
                _coerce_object_mapping(data.get("capacitors"), field_name="capacitors")
            ),
            inductors=PcbSvgInductorConfig.from_dict(
                _coerce_object_mapping(data.get("inductors"), field_name="inductors")
            ),
            resistors=PcbSvgResistorConfig.from_dict(
                _coerce_object_mapping(data.get("resistors"), field_name="resistors")
            ),
            pad_labels=PcbSvgPadLabelConfig.from_dict(
                _coerce_object_mapping(data.get("pad_labels"), field_name="pad_labels")
            ),
            components=_normalize_component_overrides(
                _coerce_object_mapping(
                    data.get("components"),
                    field_name="components",
                )
            ),
            virtual_layers=_coerce_object_mapping(
                data.get("virtual_layers"),
                field_name="virtual_layers",
            ),
            layer_outputs=_normalize_layer_outputs(
                _coerce_object_mapping(
                    data.get("layer_outputs"),
                    field_name="layer_outputs",
                )
            ),
            views=views,
            authored_raw=dict(data),
        )

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "schema": self.schema,
            "global": self.global_options.to_dict(),
            "pin1": self.pin1.to_dict(),
            "layer_outputs": dict(self.layer_outputs),
            "views": [view.to_dict() for view in self.views],
        }
        if self.assembly != PcbSvgAssemblyConfig():
            result["assembly"] = self.assembly.to_dict()
        if self.dnp != PcbSvgDnpConfig():
            result["dnp"] = self.dnp.to_dict()
        if self.diodes != PcbSvgDiodeConfig():
            result["diodes"] = self.diodes.to_dict()
        if self.capacitors != PcbSvgCapacitorConfig():
            result["capacitors"] = self.capacitors.to_dict()
        if self.inductors != PcbSvgInductorConfig():
            result["inductors"] = self.inductors.to_dict()
        if self.resistors != PcbSvgResistorConfig():
            result["resistors"] = self.resistors.to_dict()
        if self.pad_labels != PcbSvgPadLabelConfig():
            result["pad_labels"] = self.pad_labels.to_dict()
        if self.components:
            result["components"] = {
                designator: override.to_dict()
                for designator, override in sorted(self.components.items())
            }
        if self.virtual_layers is not None:
            result["virtual_layers"] = dict(self.virtual_layers)
        return result

    def component_override(self, designator: str) -> PcbSvgComponentOverride | None:
        """Exact then case-insensitive lookup into ``self.components`` (handles mixed case like ``Tp3``)."""
        key = designator.strip()
        if not key:
            return None
        direct = self.components.get(key)
        if direct is not None:
            return direct
        folded = key.casefold()
        for ref, override in self.components.items():
            if ref.strip().casefold() == folded:
                return override
        return None

    def enabled_views(self) -> list[PcbSvgViewConfig]:
        return [view for view in self.views if view.enabled]

    def resolved_styles_for_view(
        self, view: PcbSvgViewConfig
    ) -> dict[str, dict[str, object]]:
        return merge_pcb_svg_styles(self.global_options.styles, view.styles)


def resolve_pcb_svg_config(value: object) -> PcbSvgConfig:
    """Validate a versioned wire config and normalize it for runtime use.

    The generated contract decoder recognizes supported schema versions while
    preserving authored presence. Compatibility migration, defaults, coercion,
    and semantic validation then produce the one neutral container consumed by
    renderers and workflows.
    """
    authored = decode_pcb_svg_config(value)
    return PcbSvgConfig.from_dict(dict(authored))


def pcb_svg_config_template_payload(
    config: PcbSvgConfig | None = None,
) -> dict[str, object]:
    """Return the generated editable config payload with optional sections exposed."""
    template = config or PcbSvgConfig.default()
    payload = template.to_dict()
    payload.setdefault("assembly", template.assembly.to_dict())
    payload.setdefault("dnp", template.dnp.to_dict())
    payload.setdefault("diodes", template.diodes.to_dict())
    payload.setdefault("components", {})
    return payload


def pcb_svg_config_text(config: PcbSvgConfig | None = None) -> str:
    """Render an editable PCB SVG config as commented JSONC."""
    return render_commented_jsonc(
        pcb_svg_config_template_payload(config),
        comments_by_path=_PCB_SVG_CONFIG_COMMENTS,
        comments_by_key=_PCB_SVG_CONFIG_KEY_COMMENTS,
    )


def resolve_config_output_path(
    output_dir: Path, pattern: str, *, board: str, view: str
) -> Path:
    """Resolve an output pattern relative to the command output directory."""
    safe_board = board.replace("/", "_").replace("\\", "_")
    safe_view = view.replace("/", "_").replace("\\", "_")
    text = pattern.format(board=safe_board, view=safe_view)
    path = Path(text)
    if not path.is_absolute():
        path = output_dir / path
    return path


def pcb_svg_virtual_family_enabled(config: PcbSvgConfig, family: str) -> bool:
    """Gate 0 check for a virtual layer family in ``pcb-svg`` / ``toon`` / ``dr``.

    Explicit ``config.virtual_layers.<family>.enabled`` (authored directly in
    ``pcb.svg.config``) overrides legacy ``config.<family>.enabled``. Never reads
    Gerber-only ``*.enabled`` flags from sibling ``fab.jsonc``.
    """
    if isinstance(config.virtual_layers, Mapping):
        sec = config.virtual_layers.get(family)
        if isinstance(sec, Mapping) and sec.get("enabled") is not None:
            return bool(sec["enabled"])
    if family in {"diodes", "capacitors", "inductors", "resistors", "pad_labels"}:
        return bool(getattr(config, family).enabled)
    return True


def pcb_svg_visibility_policy(config: PcbSvgConfig) -> object:
    """Build the unified ``altium_monkey.fab.virtual.ComponentVisibilityPolicy``
    from a resolved ``PcbSvgConfig`` (including sibling ``fab.jsonc`` inheritance
    and ``config.virtual_layers``) so pcb-svg, toon, dr, vdoc, and Gerber share one rule."""
    from .pcb_svg_virtual_options import resolve_pcb_svg_virtual_settings
    from .virtual_layers_config import build_virtual_layer_options

    settings = resolve_pcb_svg_virtual_settings(config)
    return build_virtual_layer_options(settings).visibility


__all__ = [
    "PCB_DEFAULT_SVG_SCALE",
    "PCB_SVG_CANVAS_BOUNDS_MODES",
    "PCB_SVG_COMPONENT_PROJECTION_MODES",
    "PCB_SVG_COMPONENT_SIDES",
    "PCB_SVG_CONFIG_FILENAME",
    "PCB_SVG_CONFIG_SCHEMA",
    "PCB_SVG_CONFIG_LEGACY_SCHEMAS",
    "PCB_SVG_SPECIAL_LAYERS",
    "PcbSvgAssemblyConfig",
    "PcbSvgConfig",
    "resolve_pcb_svg_config",
    "PcbSvgCanvasConfig",
    "PcbSvgCapacitorConfig",
    "PcbSvgComponentOverride",
    "PcbSvgDiodeConfig",
    "PcbSvgDnpConfig",
    "PcbSvgGlobalConfig",
    "PcbSvgInductorConfig",
    "PcbSvgPadLabelConfig",
    "PcbSvgPin1Config",
    "PcbSvgResistorConfig",
    "PcbSvgViewConfig",
    "default_pcb_svg_styles",
    "merge_pcb_svg_styles",
    "parse_pcb_layer_selector",
    "pcb_svg_physical_layer_from_token",
    "pcb_svg_virtual_family_enabled",
    "pcb_svg_visibility_policy",
    "pcb_svg_config_template_payload",
    "pcb_svg_config_text",
    "resolve_config_output_path",
]


# CLI overrides --------------------------------------------------------------


_VIEW_ALIASES = {
    "top": "top_assy_view",
    "top-view": "top_assy_view",
    "top-assy": "top_assy_view",
    "top-assy-view": "top_assy_view",
    "assy-top": "top_assy_view",
    "bottom": "bottom_assy_view",
    "bottom-view": "bottom_assy_view",
    "bottom-assy": "bottom_assy_view",
    "bottom-assy-view": "bottom_assy_view",
    "assy-bottom": "bottom_assy_view",
    "cutout": "board_cutouts",
    "cutouts": "board_cutouts",
    "board-cutouts": "board_cutouts",
    "board_cutouts": "board_cutouts",
    "top-pin1": "top_pin1_view",
    "top-pin-1": "top_pin1_view",
    "pin1-top": "top_pin1_view",
    "pin-1-top": "top_pin1_view",
    "bottom-pin1": "bottom_pin1_view",
    "bottom-pin-1": "bottom_pin1_view",
    "pin1-bottom": "bottom_pin1_view",
    "pin-1-bottom": "bottom_pin1_view",
    "top-hlr-bounds": "top_hlr_bounding_boxes",
    "top-hlr-bounding-boxes": "top_hlr_bounding_boxes",
    "hlr-bounds-top": "top_hlr_bounding_boxes",
    "bottom-hlr-bounds": "bottom_hlr_bounding_boxes",
    "bottom-hlr-bounding-boxes": "bottom_hlr_bounding_boxes",
    "hlr-bounds-bottom": "bottom_hlr_bounding_boxes",
    "top-diode": "top_diode_view",
    "top-diodes": "top_diode_view",
    "diode-top": "top_diode_view",
    "diodes-top": "top_diode_view",
    "bottom-diode": "bottom_diode_view",
    "bottom-diodes": "bottom_diode_view",
    "diode-bottom": "bottom_diode_view",
    "diodes-bottom": "bottom_diode_view",
}


def _parse_pcb_views(raw_views: str | None) -> set[str] | None:
    if raw_views is None:
        return None
    values = [token.strip().lower() for token in raw_views.split(",") if token.strip()]
    if not values:
        return None
    selected: set[str] = set()
    for value in values:
        normalized = value.replace("_", "-")
        if normalized == "all":
            return {"all"}
        if normalized == "none":
            selected.add("none")
            continue
        if normalized in {"layers", "layer", "layer-outputs"}:
            selected.add("layers")
            continue
        selected.add(_VIEW_ALIASES.get(normalized, value.replace("-", "_")))
    return selected


def _apply_pcb_view_selection(
    config: PcbSvgConfig,
    raw_views: str | None,
) -> PcbSvgConfig:
    """Apply CLI view filtering to a resolved runtime config."""
    selected = _parse_pcb_views(raw_views)
    if selected is None or "all" in selected:
        return config
    if "none" in selected and len(selected) == 1:
        config.layer_outputs["enabled"] = False
        for view in config.views:
            view.enabled = False
        return config

    config.layer_outputs["enabled"] = "layers" in selected
    known_names = {view.name for view in config.views}
    requested_views = selected - {"layers", "none"}
    unknown = requested_views - known_names
    if unknown:
        raise ValueError(
            "Unknown --views token(s): "
            + ", ".join(sorted(unknown))
            + ". Use a configured view name, layers, all, or none."
        )
    for view in config.views:
        view.enabled = view.name in requested_views
    return config


def _apply_pcb_layer_selection(
    config: PcbSvgConfig,
    raw_layers: str | None,
) -> PcbSvgConfig:
    """Apply CLI layer filtering to configured layer outputs."""
    selected_layers = parse_pcb_layer_selector(raw_layers)
    if selected_layers is not None:
        config.layer_outputs["layers"] = selected_layers
    return config


def _apply_cli_overrides(config: PcbSvgConfig, args: object) -> None:
    pcbdoc = getattr(args, "pcbdoc", None)
    if pcbdoc:
        config.global_options.pcbdoc = str(pcbdoc)
    _apply_pcb_view_selection(config, getattr(args, "pcb_views", None))
    _apply_pcb_layer_selection(config, getattr(args, "pcb_layers", None))
    svg_scale = getattr(args, "pcb_svg_scale", None)
    if svg_scale is not None:
        config.global_options.svg_scale = float(svg_scale)
    if getattr(args, "pcb_clean_output", False):
        config.global_options.clean_output = True
    parameter_source = getattr(args, "parameter_source", None)
    if parameter_source is not None:
        vl = dict(config.virtual_layers) if config.virtual_layers is not None else {}
        vl["parameter_source"] = str(parameter_source)
        config.virtual_layers = vl
