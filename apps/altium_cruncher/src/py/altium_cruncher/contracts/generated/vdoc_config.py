"""Generated from src/tsp/altium_cruncher/config/vdoc-config.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

VdocConfigInput = TypedDict("VdocConfigInput", {
    "schema": NotRequired["Literal[\"vdoc_config.a0\"]"],
    "layers": NotRequired["RecordString"],
    "pcblib_layers": NotRequired["RecordString"],
    "backup": NotRequired["bool"],
    "clear_existing": NotRequired["bool"],
    "set_layer_names": NotRequired["bool"],
    "set_layer_pairs": NotRequired["bool"],
    "designator_mode": NotRequired["VdocBakeDesignatorMode"],
    "cutouts_union_name": NotRequired["str"],
    "union_designators_with_component": NotRequired["bool"],
    "virtual_layers": NotRequired["VirtualLayersConfig"],
}, closed=True)

VirtualLayersConfig = TypedDict("VirtualLayersConfig", {
    "font_mode": NotRequired["VirtualFontMode"],
    "stroke_font": NotRequired["VirtualStrokeFont"],
    "font_family": NotRequired["str"],
    "font_bold": NotRequired["bool"],
    "dnp_mode": NotRequired["VirtualDnpMode"],
    "parameter_source": NotRequired["VirtualParameterSource"],
    "visibility": NotRequired["VirtualVisibilityConfig"],
    "cutouts": NotRequired["VirtualCutoutsConfig"],
    "pin1": NotRequired["VirtualPin1Config"],
    "diodes": NotRequired["VirtualDiodesConfig"],
    "capacitors": NotRequired["VirtualCapacitorsConfig"],
    "inductors": NotRequired["VirtualInductorsConfig"],
    "resistors": NotRequired["VirtualResistorsConfig"],
    "assembly_outlines": NotRequired["VirtualAssemblyOutlinesConfig"],
    "assembly_designators": NotRequired["VirtualAssemblyDesignatorsConfig"],
    "pad_labels": NotRequired["VirtualPadLabelsConfig"],
}, closed=True)

VirtualVisibilityConfig = TypedDict("VirtualVisibilityConfig", {
    "exclude_kinds": NotRequired["list[str]"],
    "exclude_designator_prefixes": NotRequired["list[str]"],
    "outline_parameter": NotRequired["str"],
    "designator_parameter": NotRequired["str"],
    "pin1_parameter": NotRequired["str"],
    "pad_labels_parameter": NotRequired["str"],
    "diode_parameter": NotRequired["str"],
    "capacitor_parameter": NotRequired["str"],
    "inductor_parameter": NotRequired["str"],
    "resistor_parameter": NotRequired["str"],
    "overrides": NotRequired["RecordVirtualVisibilityOverride"],
}, closed=True)

VirtualCutoutsConfig = TypedDict("VirtualCutoutsConfig", {
    "enabled": NotRequired["bool"],
    "on_profile": NotRequired["bool"],
    "scope": NotRequired["VirtualCutoutScope"],
    "hatch": NotRequired["bool"],
    "hatch_angle_deg": NotRequired["float"],
    "hatch_pitch_mm": NotRequired["float"],
    "label": NotRequired["str"],
    "outline_width_mm": NotRequired["float"],
    "hatch_line_width_mm": NotRequired["float"],
    "label_max_font_size_mm": NotRequired["float"],
    "label_fill_ratio": NotRequired["float"],
    "label_rotation_min_gain": NotRequired["float"],
    "color_mode": NotRequired["VirtualColorMode"],
}, closed=True)

VirtualPin1Config = TypedDict("VirtualPin1Config", {
    "enabled": NotRequired["bool"],
    "visibility_mode": NotRequired["VirtualBasicVisibilityMode"],
    "pad_parameter": NotRequired["str"],
    "positive_parameter": NotRequired["str"],
    "negative_parameter": NotRequired["str"],
    "exclude_designator_prefixes": NotRequired["list[str]"],
    "exclude_two_pin_prefixes": NotRequired["list[str]"],
    "diode_ak_labels": NotRequired["bool"],
    "style": NotRequired["VirtualPin1Style"],
    "knockout": NotRequired["bool"],
    "grid_pad_fill": NotRequired["bool"],
    "dot_diameter_mm": NotRequired["float | None"],
    "min_dot_diameter_mm": NotRequired["float"],
    "max_dot_diameter_mm": NotRequired["float"],
    "cap_polarity_labels": NotRequired["bool"],
    "inductor_polarity_markers": NotRequired["bool"],
    "label_orientation": NotRequired["VirtualPadLabelOrientation"],
    "color_mode": NotRequired["VirtualColorMode"],
    "overrides": NotRequired["RecordVirtualPin1Override"],
}, closed=True)

VirtualDiodesConfig = TypedDict("VirtualDiodesConfig", {
    "enabled": NotRequired["bool"],
    "visibility_mode": NotRequired["VirtualBasicVisibilityMode"],
    "cathode_parameter": NotRequired["str"],
    "anode_parameter": NotRequired["str"],
    "type_parameter": NotRequired["str"],
    "color_parameter": NotRequired["str"],
    "default_cathode_pad": NotRequired["str"],
    "cathode_pad_names": NotRequired["list[str]"],
    "color_mode": NotRequired["VirtualColorMode"],
    "designator_prefixes": NotRequired["list[str]"],
    "keywords": NotRequired["list[str]"],
    "overrides": NotRequired["RecordVirtualDiodeOverride"],
}, closed=True)

VirtualCapacitorsConfig = TypedDict("VirtualCapacitorsConfig", {
    "enabled": NotRequired["bool"],
    "visibility_mode": NotRequired["VirtualPolarityVisibilityMode"],
    "positive_parameter": NotRequired["str"],
    "negative_parameter": NotRequired["str"],
    "type_parameter": NotRequired["str"],
    "color_parameter": NotRequired["str"],
    "default_positive_pad": NotRequired["str"],
    "include_non_polarized": NotRequired["bool"],
    "show_plus_sign": NotRequired["bool"],
    "color_mode": NotRequired["VirtualColorMode"],
    "designator_prefixes": NotRequired["list[str]"],
    "keywords": NotRequired["list[str]"],
    "overrides": NotRequired["RecordVirtualCapacitorOverride"],
}, closed=True)

VirtualInductorsConfig = TypedDict("VirtualInductorsConfig", {
    "enabled": NotRequired["bool"],
    "visibility_mode": NotRequired["VirtualPolarityVisibilityMode"],
    "polarity_parameter": NotRequired["str"],
    "pin1_fallback_parameter": NotRequired["str"],
    "type_parameter": NotRequired["str"],
    "color_parameter": NotRequired["str"],
    "include_non_polarized": NotRequired["bool"],
    "color_mode": NotRequired["VirtualColorMode"],
    "designator_prefixes": NotRequired["list[str]"],
    "keywords": NotRequired["list[str]"],
    "overrides": NotRequired["RecordVirtualInductorOverride"],
}, closed=True)

VirtualResistorsConfig = TypedDict("VirtualResistorsConfig", {
    "enabled": NotRequired["bool"],
    "visibility_mode": NotRequired["VirtualBasicVisibilityMode"],
    "style": NotRequired["VirtualResistorStyle"],
    "style_parameter": NotRequired["str"],
    "color_parameter": NotRequired["str"],
    "color_mode": NotRequired["VirtualColorMode"],
    "designator_prefixes": NotRequired["list[str]"],
    "keywords": NotRequired["list[str]"],
    "overrides": NotRequired["RecordVirtualResistorOverride"],
}, closed=True)

VirtualAssemblyOutlinesConfig = TypedDict("VirtualAssemblyOutlinesConfig", {
    "enabled": NotRequired["bool"],
    "visibility_mode": NotRequired["VirtualBasicVisibilityMode"],
    "detail": NotRequired["VirtualAssemblyOutlineDetail"],
    "stroke_width_mm": NotRequired["float"],
    "detail_stroke_width_mm": NotRequired["float"],
    "dnp_crossout_stroke_width_mm": NotRequired["float | None"],
    "overrides": NotRequired["RecordVirtualAssemblyOutlineOverride"],
}, closed=True)

VirtualAssemblyDesignatorsConfig = TypedDict("VirtualAssemblyDesignatorsConfig", {
    "enabled": NotRequired["bool"],
    "visibility_mode": NotRequired["VirtualBasicVisibilityMode"],
    "min_font_size_mm": NotRequired["float"],
    "max_font_size_mm": NotRequired["float"],
    "fill_ratio": NotRequired["float"],
    "oblique_min_aspect_ratio": NotRequired["float"],
    "overrides": NotRequired["RecordBoolean"],
}, closed=True)

VirtualPadLabelsConfig = TypedDict("VirtualPadLabelsConfig", {
    "enabled": NotRequired["bool"],
    "visibility_mode": NotRequired["VirtualBasicVisibilityMode"],
    "font_mode": NotRequired["VirtualFontMode"],
    "stroke_font": NotRequired["VirtualStrokeFont"],
    "font_family": NotRequired["str"],
    "font_bold": NotRequired["bool"],
    "orientation": NotRequired["VirtualPadLabelOrientation"],
    "knockout": NotRequired["bool"],
    "fill_ratio": NotRequired["float"],
    "min_height_mm": NotRequired["float"],
    "max_height_mm": NotRequired["float"],
    "skip_empty_designators": NotRequired["bool"],
    "skip_mechanical_pads": NotRequired["bool"],
    "include_through_hole": NotRequired["bool"],
    "color_mode": NotRequired["VirtualColorMode"],
    "overrides": NotRequired["RecordBoolean"],
}, closed=True)

VirtualVisibilityOverride = TypedDict("VirtualVisibilityOverride", {
    "assembly_outline": NotRequired["bool"],
    "assembly_designator": NotRequired["bool"],
    "pin1": NotRequired["bool"],
    "pad_labels": NotRequired["bool"],
    "diodes": NotRequired["bool"],
    "capacitors": NotRequired["bool"],
    "inductors": NotRequired["bool"],
    "resistors": NotRequired["bool"],
}, closed=True)

VirtualPin1Override = TypedDict("VirtualPin1Override", {
    "enabled": NotRequired["bool"],
    "pad": NotRequired["str"],
    "style": NotRequired["VirtualPin1Style"],
    "knockout": NotRequired["bool"],
    "symbol": NotRequired["str"],
    "positive_pad": NotRequired["str"],
    "negative_pad": NotRequired["str"],
}, closed=True)

VirtualDiodeOverride = TypedDict("VirtualDiodeOverride", {
    "enabled": NotRequired["bool"],
    "cathode_pad": NotRequired["str"],
    "anode_pad": NotRequired["str"],
    "diode_type": NotRequired["str"],
    "color": NotRequired["str"],
}, closed=True)

VirtualCapacitorOverride = TypedDict("VirtualCapacitorOverride", {
    "enabled": NotRequired["bool"],
    "positive_pad": NotRequired["str"],
    "negative_pad": NotRequired["str"],
    "polarized": NotRequired["bool"],
    "color": NotRequired["str"],
}, closed=True)

VirtualInductorOverride = TypedDict("VirtualInductorOverride", {
    "enabled": NotRequired["bool"],
    "polarity_pad": NotRequired["str"],
    "polarized": NotRequired["bool"],
    "color": NotRequired["str"],
}, closed=True)

VirtualResistorOverride = TypedDict("VirtualResistorOverride", {
    "enabled": NotRequired["bool"],
    "style": NotRequired["VirtualResistorStyle"],
    "color": NotRequired["str"],
}, closed=True)

VirtualAssemblyOutlineOverride = TypedDict("VirtualAssemblyOutlineOverride", {
    "enabled": NotRequired["bool"],
    "detail": NotRequired["VirtualAssemblyOutlineDetail"],
}, closed=True)

RecordString = dict[str, str]
VdocBakeDesignatorMode = Literal["strokes", "native_text"]
VirtualFontMode = Literal["stroke", "truetype"]
VirtualStrokeFont = Literal["sans_serif", "serif", "default"]
VirtualDnpMode = Literal["omit", "crossout"]
VirtualParameterSource = Literal["pcb_then_schematic", "pcb_only"]
RecordVirtualVisibilityOverride = dict[str, VirtualVisibilityOverride]
VirtualCutoutScope = Literal["interior", "all"]
VirtualColorMode = Literal["monochrome", "shaded"]
VirtualBasicVisibilityMode = Literal["all", "explicit"]
VirtualPin1Style = Literal["dot", "square", "pad", "pin_label"]
VirtualPadLabelOrientation = Literal["pad", "orthogonal", "upright"]
RecordVirtualPin1Override = dict[str, VirtualPin1Override]
RecordVirtualDiodeOverride = dict[str, VirtualDiodeOverride]
VirtualPolarityVisibilityMode = Literal["all", "polarized_only", "explicit"]
RecordVirtualCapacitorOverride = dict[str, VirtualCapacitorOverride]
RecordVirtualInductorOverride = dict[str, VirtualInductorOverride]
VirtualResistorStyle = Literal["zigzag", "box"]
RecordVirtualResistorOverride = dict[str, VirtualResistorOverride]
VirtualAssemblyOutlineDetail = Literal["simple", "detail", "bounding_box"]
RecordVirtualAssemblyOutlineOverride = dict[str, VirtualAssemblyOutlineOverride]
RecordBoolean = dict[str, bool]
