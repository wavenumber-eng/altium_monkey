"""Generated from src/tsp/altium_cruncher/outputs/fab-report.tsp. Do not edit."""

from __future__ import annotations

from typing import Literal, Never, NotRequired
from typing_extensions import TypedDict

FabReportA0 = TypedDict("FabReportA0", {
    "schema": "Literal[\"fab.report.a0\"]",
    "board": "str",
    "project": "str | None",
    "diagnostics": "list[FabDiagnostic]",
    "gerber_folder": "str",
    "seconds": "Seconds",
    "error": "str | None",
    "stages": "RecordSeconds",
    "layers": "list[FabLayer]",
    "error_codes": "RecordCount",
    "warning_codes": "RecordCount",
    "drill": "FabDrill | None",
    "odbpp": NotRequired["FabOdbpp"],
    "omitted": "list[FabOmitted]",
    "font_policy": "Literal[\"altium\"] | Literal[\"embedded_first\"]",
    "installed_fonts": "FabInstalledFonts | None",
    "fonts": "list[FabFontUse]",
    "font_diagnostics": "list[FabDiagnostic]",
}, closed=True)

FabDiagnostic = TypedDict("FabDiagnostic", {
    "severity": "Literal[\"error\"] | Literal[\"warning\"] | Literal[\"info\"]",
    "code": "str",
    "message": "str",
    "source": "str | None",
}, closed=True)

FabLayer = TypedDict("FabLayer", {
    "file": "str",
    "layer": "str",
    "role": "Literal[\"conductor\"] | Literal[\"solder_mask\"] | Literal[\"paste\"] | Literal[\"silkscreen\"] | Literal[\"mechanical\"] | Literal[\"profile\"] | Literal[\"keepout\"] | Literal[\"pad_master\"] | Literal[\"drill_guide\"] | Literal[\"drill_drawing\"] | Literal[\"cutouts\"] | Literal[\"pin1\"] | Literal[\"diodes\"] | Literal[\"capacitors\"] | Literal[\"inductors\"] | Literal[\"resistors\"] | Literal[\"assembly_drawing\"] | Literal[\"pad_labels\"]",
    "status": "Literal[\"written\"] | Literal[\"partial\"] | Literal[\"empty\"] | Literal[\"unavailable\"]",
    "items": "Count | None",
    "cause": "str | None",
    "note": "str | None",
    "seconds": "Seconds",
    "diagnostics": "list[FabDiagnostic]",
}, closed=True)

FabDrill = TypedDict("FabDrill", {
    "status": "Literal[\"written\"] | Literal[\"partial\"] | Literal[\"empty\"]",
    "seconds": "Seconds",
    "files": "list[FabDrillFile]",
    "diagnostics": "list[FabDiagnostic]",
}, closed=True)

FabOdbpp = TypedDict("FabOdbpp", {
    "folder": "str",
    "units": "Literal[\"inch\"] | Literal[\"mm\"]",
    "archive": "Literal[\"tgz\"] | Literal[\"zip\"] | Literal[\"directory\"]",
    "plane_mode": "Literal[\"positive\"] | Literal[\"negative\"]",
    "status": "Literal[\"written\"] | Literal[\"partial\"] | Literal[\"empty\"]",
    "seconds": "Seconds",
    "file_count": "Count",
    "features": "Count | None",
    "files": "list[FabOdbppFile]",
    "diagnostics": "list[FabDiagnostic]",
}, closed=True)

FabOmitted = TypedDict("FabOmitted", {
    "output": "str",
    "files": "str",
    "reason": "str",
}, closed=True)

FabInstalledFonts = TypedDict("FabInstalledFonts", {
    "kind": "Literal[\"standard\"] | Literal[\"standard and this machine\"] | Literal[\"recorded\"]",
    "font_files": "list[str]",
    "font_folders": "list[str]",
}, closed=True)

FabFontUse = TypedDict("FabFontUse", {
    "family": "str",
    "bold": "bool",
    "italic": "bool",
    "texts": "Count",
    "layers": "list[str]",
    "first_source": "FabFontSource | None",
    "altium": "Literal[\"embedded\"] | Literal[\"installed\"] | Literal[\"replaced\"] | Literal[\"default_face\"]",
    "replaced_reason": "FabReplacedReason | None",
    "altium_face": "str",
    "face": "str",
    "record": "Count | None",
    "policy": "Literal[\"altium\"] | Literal[\"embedded_first\"]",
    "differs_from_altium": "bool",
    "standard": "bool",
    "embedded": "bool",
    "embedded_copy_differs": "bool",
    "drawn_from": "Literal[\"record\"] | Literal[\"installed_file\"] | Literal[\"embedded_copy\"] | Literal[\"stand_in\"] | Literal[\"none\"]",
    "file": "str | None",
    "given_file": "bool",
    "stand_in": "str | None",
    "stand_in_face": "str | None",
    "metric_compatible": "bool",
    "healed_shift": "Count",
    "simulated_bold": "bool",
    "simulated_italic": "bool",
    "embedded_faces": "list[str]",
    "installed_styles": "list[str]",
    "unconfirmed": "str | None",
    "installed_cff": "bool",
    "code": "Literal[\"text_font_missing\"] | Literal[\"font_policy_differs\"] | Literal[\"font_replaced\"] | Literal[\"font_default_face\"] | Literal[\"font_not_embedded\"] | Literal[\"font_stand_in_approximate\"] | Literal[\"font_rule_unconfirmed\"] | Literal[\"font_embedded_copy_used\"] | Literal[\"font_stand_in\"] | Literal[\"font_drawn\"]",
    "severity": "Literal[\"error\"] | Literal[\"warning\"] | Literal[\"info\"]",
    "message": "str",
    "advice": "str | None",
    "policy_reason": "str | None",
}, closed=True)

FabDrillFile = TypedDict("FabDrillFile", {
    "file": "str",
    "kind": "Literal[\"round\"] | Literal[\"slot\"] | Literal[\"square\"] | Literal[\"rect\"] | Literal[\"counterhole\"] | Literal[\"board_edge_rout\"]",
    "plated": "bool | None",
    "span": "list[str] | None",
    "holes": "Count",
}, closed=True)

FabOdbppFile = TypedDict("FabOdbppFile", {
    "file": "str",
    "bytes": "Count",
    "features": "Count | None",
}, closed=True)

FabFontSource = TypedDict("FabFontSource", {
    "source": "tuple[str, int] | None",
    "designator": "str",
    "location": "tuple[float, float] | None",
}, closed=True)

Seconds = float
RecordSeconds = dict[str, Seconds]
Count = int
RecordCount = dict[str, Count]
FabReplacedReason = Literal["style_not_installed"] | Literal["style_not_embedded"] | Literal["not_found"]
