"""Generated from src/tsp/altium_cruncher/config/pcb-svg.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

PcbSvgConfigInput = TypedDict("PcbSvgConfigInput", {
    "schema": NotRequired["Literal[\"pcb.svg.config.a1\"] | Literal[\"pcb.svg.config.a0\"] | None"],
    "global": NotRequired["GlobalOptions | None"],
    "assembly": NotRequired["AssemblyOptionsA1 | None"],
    "dnp": NotRequired["DnpOptions | None"],
    "diodes": NotRequired["DiodeOptions | None"],
    "pin1": NotRequired["Pin1Options | None"],
    "pad_labels": NotRequired["PadLabelOptions | None"],
    "virtual_layers": NotRequired["VirtualLayersConfig | None"],
    "components": NotRequired["RecordComponentOverride | None"],
    "layer_outputs": NotRequired["LayerOutputOptions | None"],
    "views": NotRequired["list[ViewOptions] | None"],
}, extra_items="object")

GlobalOptions = TypedDict("GlobalOptions", {
    "pcbdoc": NotRequired["str | None"],
    "canvas": NotRequired["CanvasOptions | None"],
    "include_metadata": NotRequired["bool | None | float | str"],
    "show_empty_layers": NotRequired["bool | None | float | str"],
    "clip_to_outline": NotRequired["bool | None | float | str"],
    "clip_holes_from_copper": NotRequired["bool | None | float | str"],
    "mirror_bottom_view": NotRequired["bool | None | float | str"],
    "svg_scale": NotRequired["float | None | bool | str"],
    "clean_output": NotRequired["bool | None | float | str"],
    "styles": NotRequired["StyleTable | None"],
}, extra_items="object")

AssemblyOptionsA1 = TypedDict("AssemblyOptionsA1", {
    "default_projection": NotRequired["Literal[\"detail\"] | Literal[\"outline\"] | Literal[\"simple\"] | Literal[\"bounding_box\"] | Literal[\"none\"] | Literal[\"silhouette\"] | Literal[\"profile\"] | Literal[\"bounding-box\"] | Literal[\"bbox\"] | Literal[\"box\"] | Literal[\"bounds\"] | Literal[\"off\"] | Literal[\"disabled\"] | None | str"],
    "dnp_projection": NotRequired["Literal[\"detail\"] | Literal[\"outline\"] | Literal[\"simple\"] | Literal[\"bounding_box\"] | Literal[\"none\"] | Literal[\"silhouette\"] | Literal[\"profile\"] | Literal[\"bounding-box\"] | Literal[\"bbox\"] | Literal[\"box\"] | Literal[\"bounds\"] | Literal[\"off\"] | Literal[\"disabled\"] | None | str"],
    "designator_color": NotRequired["str | None"],
    "dnp_designator_color": NotRequired["str | None"],
    "hide_silkscreen_designators": NotRequired["bool | None | float | str"],
    "exclude_kinds": NotRequired["list[str] | None"],
    "exclude_designator_prefixes": NotRequired["list[str] | None"],
    "outline_parameter": NotRequired["str | None"],
    "designator_parameter": NotRequired["str | None"],
    "pin1_parameter": NotRequired["str | None"],
}, closed=True)

DnpOptions = TypedDict("DnpOptions", {
    "color": NotRequired["str | None"],
    "hatch": NotRequired["bool | None | float | str"],
    "hatch_spacing_mm": NotRequired["float | None | bool | str"],
    "hatch_angle_deg": NotRequired["float | None | bool | str"],
    "hatch_line_width_mm": NotRequired["float | None | bool | str"],
}, closed=True)

DiodeOptions = TypedDict("DiodeOptions", {
    "enabled": NotRequired["bool | None | float | str"],
    "line_art": NotRequired["bool | None | float | str"],
    "marker_color": NotRequired["str | None"],
    "numeric_cathode_pad": NotRequired["str | None"],
    "default_cathode_pad": NotRequired["str | None"],
    "cathode_pad_names": NotRequired["list[str] | None"],
    "designator_prefixes": NotRequired["list[str] | None"],
    "parameter_terms": NotRequired["list[str] | None"],
    "keywords": NotRequired["list[str] | None"],
    "color_mode": NotRequired["Literal[\"monochrome\"] | Literal[\"shaded\"] | None | None"],
    "cathode_parameter": NotRequired["str | None"],
    "anode_parameter": NotRequired["str | None"],
    "type_parameter": NotRequired["str | None"],
    "color_parameter": NotRequired["str | None"],
}, closed=True)

Pin1Options = TypedDict("Pin1Options", {
    "exclude_designator_prefixes": NotRequired["list[str] | None"],
    "exclude_two_pin_prefixes": NotRequired["list[str] | None"],
    "diode_ak_labels": NotRequired["bool | None | float | str"],
    "style": NotRequired["Literal[\"dot\"] | Literal[\"square\"] | Literal[\"pad\"] | Literal[\"pin_label\"] | None | None"],
    "knockout": NotRequired["bool | None | float | str"],
    "grid_pad_fill": NotRequired["bool | None | float | str"],
    "pad_parameter": NotRequired["str | None"],
    "positive_parameter": NotRequired["str | None"],
    "negative_parameter": NotRequired["str | None"],
    "dot_diameter_mm": NotRequired["float | None | None | bool | str"],
    "min_dot_diameter_mm": NotRequired["float | None | None | bool | str"],
    "max_dot_diameter_mm": NotRequired["float | None | None | bool | str"],
    "cap_polarity_labels": NotRequired["bool | None | float | str"],
    "inductor_polarity_markers": NotRequired["bool | None | float | str"],
    "label_orientation": NotRequired["Literal[\"pad\"] | Literal[\"orthogonal\"] | Literal[\"upright\"] | None | None"],
    "color_mode": NotRequired["Literal[\"monochrome\"] | Literal[\"shaded\"] | None | None"],
}, closed=True)

PadLabelOptions = TypedDict("PadLabelOptions", {
    "enabled": NotRequired["bool | None | float | str"],
    "font_mode": NotRequired["Literal[\"stroke\"] | Literal[\"truetype\"] | None | None"],
    "stroke_font": NotRequired["Literal[\"sans_serif\"] | Literal[\"serif\"] | Literal[\"default\"] | None | None"],
    "font_family": NotRequired["str | None"],
    "font_bold": NotRequired["bool | None | float | str"],
    "knockout": NotRequired["bool | None | float | str"],
    "orientation": NotRequired["Literal[\"pad\"] | Literal[\"orthogonal\"] | Literal[\"upright\"] | None | None"],
    "fill_ratio": NotRequired["float | None | None | bool | str"],
    "min_height_mm": NotRequired["float | None | None | bool | str"],
    "max_height_mm": NotRequired["float | None | None | bool | str"],
    "skip_empty_designators": NotRequired["bool | None | float | str"],
    "skip_mechanical_pads": NotRequired["bool | None | float | str"],
    "include_through_hole": NotRequired["bool | None | float | str"],
    "color_mode": NotRequired["Literal[\"monochrome\"] | Literal[\"shaded\"] | None | None"],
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

LayerOutputOptions = TypedDict("LayerOutputOptions", {
    "enabled": NotRequired["bool | None | float | str"],
    "layers": NotRequired["Literal[\"auto\"] | Literal[\"AUTO\"] | list[str] | None | str"],
    "include_special_layers": NotRequired["list[Literal[\"BOARD_SUBSTRATE\"] | Literal[\"BOARD_OUTLINE\"] | Literal[\"BOARD_CUTOUTS\"] | Literal[\"CUTOUTS\"] | Literal[\"DRILLS\"] | Literal[\"SLOTS\"] | Literal[\"ASSEMBLY_HLR_TOP\"] | Literal[\"ASSEMBLY_HLR_BOTTOM\"] | Literal[\"ASSEMBLY_OUTLINES_TOP\"] | Literal[\"ASSEMBLY_OUTLINES_BOTTOM\"] | Literal[\"ASSEMBLY_DESIGNATORS_TOP\"] | Literal[\"ASSEMBLY_DESIGNATORS_BOTTOM\"] | Literal[\"PIN1_TOP\"] | Literal[\"PIN1_BOTTOM\"] | Literal[\"POLARITY_TOP\"] | Literal[\"POLARITY_BOTTOM\"] | Literal[\"DIODES_TOP\"] | Literal[\"DIODES_BOTTOM\"] | Literal[\"CAPACITORS_TOP\"] | Literal[\"CAPACITORS_BOTTOM\"] | Literal[\"INDUCTORS_TOP\"] | Literal[\"INDUCTORS_BOTTOM\"] | Literal[\"RESISTORS_TOP\"] | Literal[\"RESISTORS_BOTTOM\"] | Literal[\"PAD_LABELS_TOP\"] | Literal[\"PAD_LABELS_BOTTOM\"] | Literal[\"SOLDERMASK_FILM_TOP\"] | Literal[\"SOLDERMASK_FILM_BOTTOM\"] | Literal[\"SURFACE_COPPER_TOP\"] | Literal[\"SURFACE_COPPER_BOTTOM\"] | Literal[\"BEND_LINES\"] | Literal[\"ILLUSTRATION_TOP\"] | Literal[\"ILLUSTRATION_BOTTOM\"] | str] | None"],
    "output_dir": NotRequired["str | None"],
}, extra_items="object")

ViewOptions = TypedDict("ViewOptions", {
    "name": "str",
    "enabled": NotRequired["bool | None | float | str"],
    "group_id": NotRequired["str | None"],
    "output_svg": NotRequired["str | None"],
    "layers": NotRequired["list[str] | None"],
    "mirror": NotRequired["bool | None | None | float | str"],
    "assembly_hlr_mode": NotRequired["Literal[\"outline\"] | Literal[\"simple\"] | Literal[\"detail\"] | Literal[\"detailed\"] | Literal[\"bounding_box\"] | Literal[\"none\"] | Literal[\"silhouette\"] | Literal[\"profile\"] | Literal[\"bounding-box\"] | Literal[\"bbox\"] | Literal[\"box\"] | Literal[\"off\"] | None | str"],
    "styles": NotRequired["StyleTable | None"],
    "description": NotRequired["str | None"],
}, closed=True)

CanvasOptions = TypedDict("CanvasOptions", {
    "bounds": NotRequired["Literal[\"board_outline\"] | Literal[\"all_geometry\"] | Literal[\"board\"] | Literal[\"outline\"] | Literal[\"board_profile\"] | Literal[\"legacy\"] | Literal[\"all\"] | Literal[\"rendered_view\"] | Literal[\"rendered_geometry\"] | None | str"],
    "margin_mm": NotRequired["float | None | bool | str"],
}, closed=True)

StyleTable = TypedDict("StyleTable", {
    "illustration": NotRequired["IllustrationStyle"],
    "assembly_designators": NotRequired["AssemblyDesignatorsStyle"],
    "board_substrate": NotRequired["BoardSubstrateStyle"],
    "soldermask_film": NotRequired["SoldermaskFilmStyle"],
    "bend_lines": NotRequired["BendLinesStyle"],
    "assembly_hlr": NotRequired["AssemblyHlrStyle"],
    "board_outline": NotRequired["BoardOutlineStyle"],
    "board_cutouts": NotRequired["BoardCutoutsStyle"],
    "drills": NotRequired["HoleStyle"],
    "slots": NotRequired["HoleStyle"],
    "copper_traces": NotRequired["CopperTracesStyle"],
    "vias": NotRequired["ViasStyle"],
    "copper_polygons": NotRequired["CopperPolygonsStyle"],
    "smd_pads": NotRequired["SmdPadsStyle"],
    "through_hole_pads": NotRequired["ThroughHolePadsStyle"],
    "silkscreen_component_graphics": NotRequired["SilkscreenComponentGraphicsStyle"],
    "silkscreen_designators": NotRequired["SilkscreenDesignatorsStyle"],
    "silkscreen_board_graphics": NotRequired["SilkscreenBoardGraphicsStyle"],
    "silkscreen_surface": NotRequired["SilkscreenSurfaceStyle"],
    "pin1_marker": NotRequired["Pin1MarkerStyle"],
    "keepout": NotRequired["KeepoutStyle"],
}, extra_items="StyleObject")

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

ComponentOverride = TypedDict("ComponentOverride", {
    "side": NotRequired["Literal[\"top\"] | Literal[\"bottom\"] | Literal[\"toplayer\"] | Literal[\"bottomlayer\"] | Literal[\"top_layer\"] | Literal[\"bottom_layer\"] | Literal[\"top-layer\"] | Literal[\"bottom-layer\"] | None | None | str"],
    "projection": NotRequired["Literal[\"detail\"] | Literal[\"outline\"] | Literal[\"simple\"] | Literal[\"bounding_box\"] | Literal[\"none\"] | Literal[\"silhouette\"] | Literal[\"profile\"] | Literal[\"bounding-box\"] | Literal[\"bbox\"] | Literal[\"box\"] | Literal[\"bounds\"] | Literal[\"off\"] | Literal[\"disabled\"] | None | None | str"],
    "assembly_hlr": NotRequired["AssemblyHlrStyle | None"],
    "pin1_enabled": NotRequired["bool | None | None | float | str"],
    "pin1_pad": NotRequired["str | None"],
    "pin1_style": NotRequired["Literal[\"dot\"] | Literal[\"square\"] | Literal[\"pad\"] | Literal[\"pin_label\"] | None"],
    "pin1_knockout": NotRequired["bool | None | None | float | str"],
    "pin1_symbol": NotRequired["str | None"],
    "positive_pad": NotRequired["str | None"],
    "negative_pad": NotRequired["str | None"],
    "cathode_pad": NotRequired["str | None"],
    "anode_pad": NotRequired["str | None"],
    "diode_type": NotRequired["str | None"],
    "diode_color": NotRequired["str | None"],
    "diode": NotRequired["bool | None | None | float | str"],
    "diode_line_art": NotRequired["bool | None | None | float | str"],
    "capacitor": NotRequired["bool | None | None | float | str"],
    "capacitor_polarized": NotRequired["bool | None | None | float | str"],
    "capacitor_color": NotRequired["str | None"],
    "inductor": NotRequired["bool | None | None | float | str"],
    "inductor_polarity_pad": NotRequired["str | None"],
    "inductor_polarized": NotRequired["bool | None | None | float | str"],
    "inductor_color": NotRequired["str | None"],
    "resistor": NotRequired["bool | None | None | float | str"],
    "resistor_style": NotRequired["Literal[\"zigzag\"] | Literal[\"box\"] | None"],
    "resistor_color": NotRequired["str | None"],
    "show_designator": NotRequired["bool | None | None | float | str"],
}, closed=True)

IllustrationStyle = TypedDict("IllustrationStyle", {
    "enabled": NotRequired["bool | float | str"],
    "line_width_mm": NotRequired["float | bool | str"],
    "opacity": NotRequired["float | bool | str"],
    "line_mode": NotRequired["Literal[\"lines\"] | Literal[\"arcs\"] | Literal[\"curves\"] | str"],
    "arc_tolerance_mm": NotRequired["float | bool | str"],
}, extra_items="object")

AssemblyDesignatorsStyle = TypedDict("AssemblyDesignatorsStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
    "stroke_color": NotRequired["str"],
    "stroke_width_mm": NotRequired["float | bool | str"],
    "fill_ratio": NotRequired["float | bool | str"],
    "max_font_size_mm": NotRequired["float | bool | str"],
    "min_font_size_mm": NotRequired["float | bool | str"],
    "oblique_min_aspect_ratio": NotRequired["float | bool | str"],
    "font_family": NotRequired["str"],
    "font_weight": NotRequired["str"],
    "opacity": NotRequired["float | bool | str"],
}, extra_items="object")

BoardSubstrateStyle = TypedDict("BoardSubstrateStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
    "rigid_color": NotRequired["str"],
    "flex_color": NotRequired["str"],
}, extra_items="object")

SoldermaskFilmStyle = TypedDict("SoldermaskFilmStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
    "coverlay_color": NotRequired["str"],
    "opacity": NotRequired["float | bool | str"],
}, extra_items="object")

BendLinesStyle = TypedDict("BendLinesStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
    "opacity": NotRequired["float | bool | str"],
    "line_width_mm": NotRequired["float | bool | str"],
    "line_style": NotRequired["Literal[\"solid\"] | Literal[\"dashed\"] | str"],
    "dash_length_mm": NotRequired["float | bool | str"],
    "dash_gap_mm": NotRequired["float | bool | str"],
    "extension_mm": NotRequired["float | bool | str"],
}, extra_items="object")

AssemblyHlrStyle = TypedDict("AssemblyHlrStyle", {
    "projection_algorithm": NotRequired["Literal[\"fast\"]"],
    "outline_algorithm": NotRequired["Literal[\"fast-mesh-shadow\"] | Literal[\"mesh-shadow\"]"],
    "fast": NotRequired["FastHlrOptions"],
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
    "line_width_mm": NotRequired["float | bool | str"],
    "round_digits": NotRequired["float | bool | str"],
    "union_polygons": NotRequired["bool | float | str"],
    "line_mode": NotRequired["Literal[\"lines\"] | Literal[\"arcs\"] | Literal[\"curves\"] | str"],
    "arc_tolerance_mm": NotRequired["float | bool | str"],
}, extra_items="object")

BoardOutlineStyle = TypedDict("BoardOutlineStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
    "line_width_mm": NotRequired["float | bool | str"],
}, extra_items="object")

BoardCutoutsStyle = TypedDict("BoardCutoutsStyle", {
    "enabled": NotRequired["bool | float | str"],
    "scope": NotRequired["Literal[\"all\"] | Literal[\"interior\"]"],
    "outline_opacity": NotRequired["float | bool | str"],
    "hatch_color": NotRequired["str"],
    "hatch_opacity": NotRequired["float | bool | str"],
    "label": NotRequired["str"],
    "label_color": NotRequired["str"],
    "label_opacity": NotRequired["float | bool | str"],
    "label_max_font_size_mm": NotRequired["float | bool | str"],
    "label_fill_ratio": NotRequired["float | bool | str"],
    "label_rotation_min_gain": NotRequired["float | bool | str"],
    "font_family": NotRequired["str"],
    "font_weight": NotRequired["str"],
    "color": NotRequired["str"],
    "hatch": NotRequired["bool | float | str"],
    "hatch_spacing_mm": NotRequired["float | bool | str"],
    "hatch_angle_deg": NotRequired["float | bool | str"],
    "hatch_line_width_mm": NotRequired["float | bool | str"],
    "outline_style": NotRequired["Literal[\"solid\"] | Literal[\"dashed\"] | str"],
    "outline_dash_mm": NotRequired["float | bool | str"],
    "outline_width_mm": NotRequired["float | bool | str"],
}, extra_items="object")

HoleStyle = TypedDict("HoleStyle", {
    "enabled": NotRequired["bool | float | str"],
    "plated_color": NotRequired["str"],
    "non_plated_color": NotRequired["str"],
    "outline": NotRequired["bool | float | str"],
    "outline_width_mm": NotRequired["float | bool | str"],
    "respect_tenting": NotRequired["bool | float | str"],
    "opacity": NotRequired["float | bool | str"],
}, extra_items="object")

CopperTracesStyle = TypedDict("CopperTracesStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
}, extra_items="object")

ViasStyle = TypedDict("ViasStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
}, extra_items="object")

CopperPolygonsStyle = TypedDict("CopperPolygonsStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
}, extra_items="object")

SmdPadsStyle = TypedDict("SmdPadsStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
}, extra_items="object")

ThroughHolePadsStyle = TypedDict("ThroughHolePadsStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
}, extra_items="object")

SilkscreenComponentGraphicsStyle = TypedDict("SilkscreenComponentGraphicsStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
}, extra_items="object")

SilkscreenDesignatorsStyle = TypedDict("SilkscreenDesignatorsStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
}, extra_items="object")

SilkscreenBoardGraphicsStyle = TypedDict("SilkscreenBoardGraphicsStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
}, extra_items="object")

SilkscreenSurfaceStyle = TypedDict("SilkscreenSurfaceStyle", {
    "clip_mode": NotRequired["Literal[\"none\"] | Literal[\"board\"] | Literal[\"film\"] | str"],
}, extra_items="object")

Pin1MarkerStyle = TypedDict("Pin1MarkerStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
    "dot_diameter_mm": NotRequired["float | bool | str"],
    "min_dot_diameter_mm": NotRequired["float | bool | str"],
    "diode_label_opacity": NotRequired["float | bool | str"],
    "font_family": NotRequired["str"],
    "font_weight": NotRequired["str"],
}, extra_items="object")

KeepoutStyle = TypedDict("KeepoutStyle", {
    "enabled": NotRequired["bool | float | str"],
    "color": NotRequired["str"],
}, extra_items="object")

FastHlrOptions = TypedDict("FastHlrOptions", {
    "include_hidden": NotRequired["bool | float | str"],
    "include_boundaries": NotRequired["bool | float | str"],
    "include_creases": NotRequired["bool | float | str"],
    "include_silhouettes": NotRequired["bool | float | str"],
    "suppress_coplanar_seams": NotRequired["bool | float | str"],
}, extra_items="object")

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

RecordComponentOverride = dict[str, ComponentOverride]
RecordUnknown = dict[str, object]
VirtualFontMode = Literal["stroke", "truetype"]
VirtualStrokeFont = Literal["sans_serif", "serif", "default"]
VirtualDnpMode = Literal["omit", "crossout"]
VirtualParameterSource = Literal["pcb_then_schematic", "pcb_only"]
StyleObject = dict[str, object]
RecordStyleObject = dict[str, StyleObject]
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
