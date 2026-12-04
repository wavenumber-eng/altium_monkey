"""Resolve configured assembly HLR projection modes and Geometer options."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math
from typing import Literal, cast

from .altium_cruncher_pcb_svg_assembly_projection import AssemblyProjectionOptions
from .altium_cruncher_pcb_svg_config import (
    PcbSvgComponentOverride,
    PcbSvgConfig,
    PcbSvgViewConfig,
)
from .pcb_svg_helpers import (
    style_bool,
    style_color,
    style_float,
    style_int,
    svg_symbol_mode,
)

ASSEMBLY_HLR_EDGE_FLAG_KEYS = frozenset(
    {
        "edge_v_sharp",
        "edge_v_outline",
        "edge_v_smooth",
        "edge_v_sewn",
        "edge_v_iso",
        "edge_h_sharp",
        "edge_h_outline",
        "edge_h_smooth",
        "edge_h_sewn",
        "edge_h_iso",
    }
)


def resolved_hlr_projection_mode(config: PcbSvgConfig, view: PcbSvgViewConfig) -> str:
    """A view's detail mode follows a non-default assembly projection policy."""
    mode = str(view.assembly_hlr_mode or "detail").strip().lower()
    if mode == "detail" and config.assembly != type(config.assembly)():
        return config.assembly.default_projection
    return mode


@dataclass(frozen=True, slots=True)
class HlrComponentPolicy:
    """Projection mode and assembly_hlr style of each component in one HLR view.

    Per-designator ``components`` overrides on the drawn side replace the view's
    mode and merge their ``assembly_hlr`` values over the view style.
    """

    side: str
    mode: str
    style: Mapping[str, object]
    overrides: Mapping[str, PcbSvgComponentOverride]
    hidden: frozenset[str] = frozenset()

    @classmethod
    def for_view(
        cls,
        config: PcbSvgConfig,
        view: PcbSvgViewConfig,
        styles: Mapping[str, Mapping[str, object]],
        sides: Mapping[str, str],
        *,
        side: str,
        hidden: frozenset[str] = frozenset(),
    ) -> HlrComponentPolicy:
        """The view's policy for one side; ``sides`` names each component's
        face by its designator, which places a per-designator override."""
        return cls(
            side=side,
            mode=svg_symbol_mode(resolved_hlr_projection_mode(config, view)),
            style=dict(styles.get("assembly_hlr", {})),
            overrides={
                designator: override
                for designator, override in config.components.items()
                if (override.side or sides.get(designator)) == side
            },
            hidden=hidden,
        )

    def projection(self, designator: str) -> str:
        """simple, detail, bounding_box or none for one component."""
        if designator in self.hidden:
            return "none"
        override = self.overrides.get(designator)
        if override is None or override.projection is None:
            return self.mode
        return svg_symbol_mode(override.projection)

    def skipped(self) -> set[str]:
        """Designators drawn as pad boxes or not at all instead of projections."""
        return set(self.hidden) | {
            designator
            for designator in self.overrides
            if self.projection(designator) not in {"simple", "detail"}
        }

    def has_style(self, designator: str) -> bool:
        override = self.overrides.get(designator)
        return override is not None and bool(override.assembly_hlr)

    def style_for(self, designator: str) -> dict[str, object]:
        override = self.overrides.get(designator)
        if override is None or not override.assembly_hlr:
            return dict(self.style)
        return {**self.style, **override.assembly_hlr}

    def options_for(self, designator: str) -> AssemblyProjectionOptions:
        return assembly_projection_options_from_style(
            side=self.side, style=self.style_for(designator)
        )

    def paint_for(self, designator: str) -> tuple[str, float]:
        """Stroke colour and line width in mm."""
        style = {"assembly_hlr": self.style_for(designator)}
        return (
            style_color(style, "assembly_hlr", "#F59E0B"),
            style_float(style, "assembly_hlr", "line_width_mm", 0.12),
        )

    def validate(self) -> None:
        """Raise ValueError for an invalid view or component assembly_hlr value."""
        for designator in ("", *self.overrides):
            self.options_for(designator)
            self.paint_for(designator)


def optional_assembly_hlr_str(style: dict[str, object], key: str) -> str | None:
    value = style.get(key)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def optional_assembly_hlr_float(style: dict[str, object], key: str) -> float | None:
    value = style.get(key)
    if value is None:
        return None
    if not isinstance(value, (int, float, str)):
        raise ValueError(f"Invalid pcb-svg assembly_hlr.{key}")
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid pcb-svg assembly_hlr.{key}") from exc


def optional_assembly_hlr_bool(style: dict[str, object], key: str) -> bool | None:
    if key not in style:
        return None
    return style_bool({"assembly_hlr": style}, "assembly_hlr", key, False)


def assembly_fast_options(style: dict[str, object]) -> dict[str, object] | None:
    value = style.get("fast")
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("pcb-svg assembly_hlr.fast must be an object")
    return dict(value)


def assembly_edge_flags(style: dict[str, object]) -> dict[str, bool] | None:
    style_table = {"assembly_hlr": style}
    return {
        key: style_bool(style_table, "assembly_hlr", key, False)
        for key in ASSEMBLY_HLR_EDGE_FLAG_KEYS
        if key in style
    } or None


_CURVE_LINE_MODES = frozenset({"lines", "arcs", "curves"})


def _assembly_hlr_line_mode(
    style: dict[str, object],
) -> Literal["lines", "arcs", "curves"] | None:
    raw = style.get("line_mode")
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("Invalid pcb-svg assembly_hlr.line_mode")
    normalized = raw.strip().lower()
    if normalized not in _CURVE_LINE_MODES:
        raise ValueError("Invalid pcb-svg assembly_hlr.line_mode")
    return cast(Literal["lines", "arcs", "curves"], normalized)


def _assembly_hlr_arc_tolerance_mm(style: dict[str, object]) -> float | None:
    value = optional_assembly_hlr_float(style, "arc_tolerance_mm")
    if value is None:
        return None
    if not math.isfinite(value) or not (1e-6 <= value <= 1.0):
        raise ValueError(
            "pcb-svg assembly_hlr.arc_tolerance_mm must be between 0.000001 and 1.0"
        )
    return value


def assembly_projection_options_from_style(
    *, side: str, style: dict[str, object]
) -> AssemblyProjectionOptions:
    style_table = {"assembly_hlr": style}
    return AssemblyProjectionOptions(
        side="bottom" if side == "bottom" else "top",
        projection_algorithm=optional_assembly_hlr_str(style, "projection_algorithm"),
        outline_algorithm=optional_assembly_hlr_str(style, "outline_algorithm"),
        fast=assembly_fast_options(style),
        round_digits=style_int(style_table, "assembly_hlr", "round_digits", 3),
        include_visible=style_bool(
            style_table, "assembly_hlr", "include_visible", True
        ),
        include_outline=style_bool(
            style_table, "assembly_hlr", "include_outline", True
        ),
        mesh_linear_deflection=optional_assembly_hlr_float(
            style, "mesh_linear_deflection"
        ),
        mesh_angular_deflection=optional_assembly_hlr_float(
            style, "mesh_angular_deflection"
        ),
        mesh_relative=optional_assembly_hlr_bool(style, "mesh_relative"),
        edge_flags=assembly_edge_flags(style),
        line_mode=_assembly_hlr_line_mode(style),
        arc_tolerance_mm=_assembly_hlr_arc_tolerance_mm(style),
    )
