"""Frozen presentation-policy view settings for schematic Paint IR emission."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SchJunctionColors:
    """Automatic Wire and Bus/Harness colors in BGR notation.

    Each integer uses its low 24 bits, matching the native color conversion.
    These explicit presentation inputs do not load machine preferences or
    change persisted manual Junction colors.
    """

    wire_bgr: int
    bus_bgr: int

    def __post_init__(self) -> None:
        for name in ("wire_bgr", "bus_bgr"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool):
                raise TypeError(f"{name} must be an int")
            if not -(1 << 63) <= value < (1 << 63):
                raise ValueError(f"{name} must fit a signed 64-bit integer")


@dataclass(frozen=True, slots=True)
class SchPaintView:
    """Editor-adornment and automatic-junction presentation policy.

    The editor batches paint policy in one settings state rather than growing
    per-call arguments. Static scenes omit grid and hotspots; editor views
    enable them. Transient tools, cursors and selection are separate concerns.

    ``junction_colors=None`` retains the deterministic standalone palette.
    Explicit colors apply to automatic Wire and Bus/Harness junctions only.
    ``auto_junctions_on_top`` draws those dots after document artwork; its
    default preserves Altium's source-by-source draw order.

    ``editor_artwork`` enables project-owned watermark and reuse-icon stand-ins,
    tagged so consumers can recognize or replace them.
    """

    grid: bool = False
    hotspots: bool = False
    unconnected_ports_left_to_right: bool = True
    editor_artwork: bool = True
    junction_colors: SchJunctionColors | None = None
    auto_junctions_on_top: bool = False
    display_strings_as_rotated: bool = True

    def __post_init__(self) -> None:
        for name in (
            "grid",
            "hotspots",
            "unconnected_ports_left_to_right",
            "editor_artwork",
            "auto_junctions_on_top",
            "display_strings_as_rotated",
        ):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a bool")
        if self.junction_colors is not None and not isinstance(
            self.junction_colors, SchJunctionColors
        ):
            raise TypeError("junction_colors must be SchJunctionColors or None")

    @classmethod
    def static_scene(
        cls,
        *,
        junction_colors: SchJunctionColors | None = None,
        auto_junctions_on_top: bool = False,
        display_strings_as_rotated: bool = True,
    ) -> SchPaintView:
        """Return a static scene with optional automatic-junction preferences."""
        return cls(
            junction_colors=junction_colors,
            auto_junctions_on_top=auto_junctions_on_top,
            display_strings_as_rotated=display_strings_as_rotated,
        )

    @classmethod
    def editor(
        cls,
        *,
        grid: bool = True,
        hotspots: bool = True,
        junction_colors: SchJunctionColors | None = None,
        auto_junctions_on_top: bool = False,
        display_strings_as_rotated: bool = True,
    ) -> SchPaintView:
        """Return an editor view retaining supplied junction preferences."""
        return cls(
            grid=grid,
            hotspots=hotspots,
            junction_colors=junction_colors,
            auto_junctions_on_top=auto_junctions_on_top,
            display_strings_as_rotated=display_strings_as_rotated,
        )


__all__ = ("SchJunctionColors", "SchPaintView")
