"""Configuration file support (`vdoc.jsonc`) for ``acr vdoc``.

Manages default safe mechanical-layer assignments (`MECHANICAL35..51`, strictly
above Altium Designer's standard `MECHANICAL1..32` footprint library layers),
commented JSONC template generation (`--init-config` and first-run auto-creation),
and loading of both dedicated `vdoc.jsonc` files and `fab.jsonc` `bake_to_pcbdoc`
sections.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

from altium_cruncher.config_json import load_json_config
from altium_cruncher.contracts.workflows import decode_vdoc_config
from altium_cruncher.virtual_layers_config import deep_merge_mappings

VDOC_CONFIG_FILENAME = "vdoc.jsonc"
VDOC_CONFIG_SCHEMA = "vdoc_config.a0"

# Dedicated high mechanical layers (35..51) keep baked virtual layers clear of
# Altium's standard M1..M32 library layers (3D bodies, courtyards, assembly, dims)
# while staying inside Altium Monkey's authored mechanical range (1..53).
DEFAULT_VDOC_LAYER_MAP: dict[str, str] = {
    "CUTOUTS": "MECHANICAL35",
    "PIN1_TOP": "MECHANICAL36",
    "PIN1_BOTTOM": "MECHANICAL37",
    "DIODES_TOP": "MECHANICAL38",
    "DIODES_BOTTOM": "MECHANICAL39",
    "ASSEMBLY_OUTLINES_TOP": "MECHANICAL40",
    "ASSEMBLY_OUTLINES_BOTTOM": "MECHANICAL41",
    "ASSEMBLY_DESIGNATORS_TOP": "MECHANICAL42",
    "ASSEMBLY_DESIGNATORS_BOTTOM": "MECHANICAL43",
    "PAD_LABELS_TOP": "MECHANICAL44",
    "PAD_LABELS_BOTTOM": "MECHANICAL45",
    "CAPACITORS_TOP": "MECHANICAL46",
    "CAPACITORS_BOTTOM": "MECHANICAL47",
    "INDUCTORS_TOP": "MECHANICAL48",
    "INDUCTORS_BOTTOM": "MECHANICAL49",
    "RESISTORS_TOP": "MECHANICAL50",
    "RESISTORS_BOTTOM": "MECHANICAL51",
}

DEFAULT_VDOC_PCBDOC_LAYERS: tuple[str, ...] = (
    "CUTOUTS",
    "PIN1_TOP",
    "PIN1_BOTTOM",
    "DIODES_TOP",
    "DIODES_BOTTOM",
    "ASSEMBLY_OUTLINES_TOP",
    "ASSEMBLY_OUTLINES_BOTTOM",
    "ASSEMBLY_DESIGNATORS_TOP",
    "ASSEMBLY_DESIGNATORS_BOTTOM",
)

DEFAULT_VDOC_PCBLIB_LAYERS: tuple[str, ...] = (
    "ASSEMBLY_OUTLINES_TOP",
    "PIN1_TOP",
    "PAD_LABELS_TOP",
)


@dataclass(frozen=True, slots=True)
class VdocConfig:
    """Resolved ``vdoc.jsonc`` baking configuration."""

    layers: dict[str, str] = field(
        default_factory=lambda: {
            key: DEFAULT_VDOC_LAYER_MAP[key] for key in DEFAULT_VDOC_PCBDOC_LAYERS
        }
    )
    pcblib_layers: dict[str, str] = field(
        default_factory=lambda: {
            key: DEFAULT_VDOC_LAYER_MAP[key] for key in DEFAULT_VDOC_PCBLIB_LAYERS
        }
    )
    backup: bool = True
    clear_existing: bool = True
    set_layer_names: bool = True
    set_layer_pairs: bool = True
    designator_mode: Literal["strokes", "native_text"] = "strokes"
    cutouts_union_name: str = "Virtual_Cutouts"
    union_designators_with_component: bool = True
    virtual_layers_overrides: dict[str, object] | None = None


def default_vdoc_config_text() -> str:
    """Return a richly commented starter ``vdoc.jsonc`` file."""
    return """// Virtual Document Bake configuration for `acr vdoc`.
// This file is JSONC: comments and trailing commas are accepted.
//
// Mechanical layers 35..51 are used by default so baked virtual layers stay
// completely above Altium Designer's standard Mechanical 1..32 footprint layers
// (3D bodies, courtyards, assembly, dimensions). Supported authored range:
// MECHANICAL1..MECHANICAL53.
//
// `acr vdoc` will refuse to overwrite any mechanical layer that already holds
// non-virtual primitives unless you remap it here or pass `--force`.
//
// Virtual-layer styling, visibility, and per-component overrides are inherited
// automatically from a sibling `fab.jsonc` when present; add a `"virtual_layers"`
// object here only if you want `acr vdoc` to override specific settings.
{
  "schema": "vdoc_config.a0",

  // Virtual layers to bake into `.PcbDoc` boards (canonical key -> Altium mechanical layer).
  "layers": {
    "CUTOUTS": "MECHANICAL35",
    "PIN1_TOP": "MECHANICAL36",
    "PIN1_BOTTOM": "MECHANICAL37",
    "DIODES_TOP": "MECHANICAL38",
    "DIODES_BOTTOM": "MECHANICAL39",
    "ASSEMBLY_OUTLINES_TOP": "MECHANICAL40",
    "ASSEMBLY_OUTLINES_BOTTOM": "MECHANICAL41",
    "ASSEMBLY_DESIGNATORS_TOP": "MECHANICAL42",
    "ASSEMBLY_DESIGNATORS_BOTTOM": "MECHANICAL43",
    // Optional virtual layers (uncomment to bake):
    // "PAD_LABELS_TOP": "MECHANICAL44",
    // "PAD_LABELS_BOTTOM": "MECHANICAL45",
    // "CAPACITORS_TOP": "MECHANICAL46",
    // "CAPACITORS_BOTTOM": "MECHANICAL47",
    // "INDUCTORS_TOP": "MECHANICAL48",
    // "INDUCTORS_BOTTOM": "MECHANICAL49",
    // "RESISTORS_TOP": "MECHANICAL50",
    // "RESISTORS_BOTTOM": "MECHANICAL51",
  },

  // Virtual layers to bake when running `acr vdoc` directly on a `.PcbLib`.
  "pcblib_layers": {
    "ASSEMBLY_OUTLINES_TOP": "MECHANICAL40",
    "PIN1_TOP": "MECHANICAL36",
    "PAD_LABELS_TOP": "MECHANICAL44",
  },

  // Create `<input>.bak` before updating a board or library in place.
  "backup": true,

  // Clear previously baked virtual primitives and virtual unions on target layers.
  "clear_existing": true,

  // Set readable display names (e.g. "Virtual Pin 1 Top") on target mechanical layers.
  "set_layer_names": true,

  // Configure Top/Bottom mechanical layer mirror pairs for paired virtual layers.
  "set_layer_pairs": true,

  // Assembly designator baking mode. Options: strokes, native_text.
  // ("strokes" works on any layer M1..M53; "native_text" emits native Altium Text records
  //  and is limited to legacy mechanical layers M1..M16.)
  "designator_mode": "strokes",

  // Altium User Union name for board-level CUTOUTS primitives.
  "cutouts_union_name": "Virtual_Cutouts",

  // Group free assembly designators with their owning component in a User Union.
  "union_designators_with_component": true,

  // Optional virtual-layer visibility & styling overrides.
  // If omitted, `acr vdoc` automatically inherits `virtual_layers` from a sibling
  // `fab.jsonc` (read-only) before applying any overrides specified here.
  // "virtual_layers": {
  //   "resistors": { "visibility_mode": "explicit" },
  //   "pad_labels": { "knockout": true },
  // },
}
"""


def write_default_vdoc_config(path: Path, *, force: bool = False) -> Path:
    """Write a starter ``vdoc.jsonc`` file to ``path``."""
    target = path.resolve()
    if target.exists() and not force:
        raise FileExistsError(f"vdoc config already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(default_vdoc_config_text(), encoding="utf-8")
    return target


def _parse_layer_dict(raw: object, *, field_name: str) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"vdoc config field {field_name!r} must be an object")
    out: dict[str, str] = {}
    for key, val in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError(
                f"vdoc config field {field_name!r} keys must be non-empty strings"
            )
        if not isinstance(val, str) or not val.strip():
            raise ValueError(
                f"vdoc config field {field_name}[{key!r}] must be a non-empty mechanical layer string"
            )
        out[key.strip()] = val.strip()
    return out


def _opt_bool(raw: Mapping[str, object], key: str, default: bool) -> bool:
    val = raw.get(key)
    if val is None:
        return default
    if not isinstance(val, bool):
        raise ValueError(f"vdoc config field {key!r} must be a boolean")
    return val


def _opt_str(raw: Mapping[str, object], key: str, default: str) -> str:
    val = raw.get(key)
    if val is None:
        return default
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"vdoc config field {key!r} must be a non-empty string")
    return val.strip()


def load_vdoc_config(path: Path) -> VdocConfig:
    """Load and validate a ``vdoc.jsonc`` (``vdoc_config.a0``) configuration file."""
    try:
        raw_loaded = load_json_config(path)
        data = cast("Mapping[str, object]", decode_vdoc_config(raw_loaded))
    except (OSError, ValueError, IndexError) as error:
        raise ValueError(f"vdoc config {path}: {error}") from error

    defaults = VdocConfig()
    layers = (
        _parse_layer_dict(data["layers"], field_name="layers")
        if "layers" in data and data["layers"] is not None
        else dict(defaults.layers)
    )
    pcblib_layers = (
        _parse_layer_dict(data["pcblib_layers"], field_name="pcblib_layers")
        if "pcblib_layers" in data and data["pcblib_layers"] is not None
        else dict(defaults.pcblib_layers)
    )
    designator_mode_raw = _opt_str(data, "designator_mode", defaults.designator_mode)
    if designator_mode_raw not in ("strokes", "native_text"):
        raise ValueError(
            f"vdoc config field 'designator_mode' must be 'strokes' or 'native_text', "
            f"got {designator_mode_raw!r}"
        )

    raw_virtual = data.get("virtual_layers")
    virtual_overrides: dict[str, object] | None = None
    if raw_virtual is not None:
        if not isinstance(raw_virtual, Mapping):
            raise ValueError("vdoc config field 'virtual_layers' must be an object")
        virtual_overrides = dict(cast("Mapping[str, object]", raw_virtual))

    return VdocConfig(
        layers=layers,
        pcblib_layers=pcblib_layers,
        backup=_opt_bool(data, "backup", defaults.backup),
        clear_existing=_opt_bool(data, "clear_existing", defaults.clear_existing),
        set_layer_names=_opt_bool(data, "set_layer_names", defaults.set_layer_names),
        set_layer_pairs=_opt_bool(data, "set_layer_pairs", defaults.set_layer_pairs),
        designator_mode=cast(Literal["strokes", "native_text"], designator_mode_raw),
        cutouts_union_name=_opt_str(
            data, "cutouts_union_name", defaults.cutouts_union_name
        ),
        union_designators_with_component=_opt_bool(
            data,
            "union_designators_with_component",
            defaults.union_designators_with_component,
        ),
        virtual_layers_overrides=virtual_overrides,
    )


__all__ = (
    "DEFAULT_VDOC_LAYER_MAP",
    "DEFAULT_VDOC_PCBDOC_LAYERS",
    "DEFAULT_VDOC_PCBLIB_LAYERS",
    "VDOC_CONFIG_FILENAME",
    "VDOC_CONFIG_SCHEMA",
    "VdocConfig",
    "deep_merge_mappings",
    "default_vdoc_config_text",
    "load_vdoc_config",
    "write_default_vdoc_config",
)
