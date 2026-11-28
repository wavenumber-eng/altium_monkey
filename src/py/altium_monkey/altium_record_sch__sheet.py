"""Schematic record model for SchRecordType.SHEET."""

from __future__ import annotations

import math
from enum import IntEnum
from typing import TYPE_CHECKING, Any

from .altium_record_types import (
    CaseInsensitiveDict,
    SchPrimitive,
    SchRecordType,
    parse_bool,
)
from .altium_serializer import (
    try_parse_dotnet_integer,
    read_dotnet_short,
    AltiumSerializer,
    read_dynamic_string_field,
    write_dynamic_string_field,
)
from .altium_sch_record_helpers import validate_record_enum_value
from .altium_sch_auxiliary_codec import _try_parse_managed_i32
from ._sch_managed_defaults import SHEET_AREA_COLOR

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager, _FontSpec
    from ._sch_paint_source_context import _PaintSourceContext


def _sheet_x_to_svg(ctx: "_PaintSourceContext", scale: float, x: float) -> float:
    return (x + ctx.offset_x) * scale


def _migrate_display_unit(value: int) -> int:
    """Apply Altium 26's display unit migration to a byte-backed value."""
    return 0 if value in {0, 2, 4, 6} else 1


def _read_byte_with_default(
    fields: CaseInsensitiveDict, name: str, default: int
) -> int:
    """Mirror Altium's byte-with-default read's Int32 parse and unchecked byte cast."""
    raw = fields.get(name)
    parsed = None if raw is None else _try_parse_managed_i32(str(raw))
    return (default if parsed is None else parsed) & 0xFF


def _split_record_coordinate(value: int) -> tuple[int, int]:
    whole = value // 100_000 if value >= 0 else -((-value) // 100_000)
    return whole, value - whole * 100_000


def _read_param_int(value: object, default: int) -> int:
    """Altium's integer read: text int.TryParse rejects reads ``default``."""
    parsed = try_parse_dotnet_integer(value, -(1 << 31), (1 << 31) - 1)
    return default if parsed is None else parsed


class SheetStyle(IntEnum):
    """
    Sheet size styles used by schematic documents.
    """

    A4 = 0
    A3 = 1
    A2 = 2
    A1 = 3
    A0 = 4
    A = 5
    B = 6  # Default: 17" x 11"
    C = 7
    D = 8
    E = 9
    LETTER = 10
    LEGAL = 11
    TABLOID = 12
    ORCAD_A = 13
    ORCAD_B = 14
    ORCAD_C = 15
    ORCAD_D = 16
    ORCAD_E = 17


# Sheet sizes in internal schematic units (10 mil per unit) for each SheetStyle.
# Public helpers convert these to mils.
SHEET_SIZES: dict[int, tuple[int, int]] = {
    # ISO A-series (metric origins)
    0: (1150, 760),  # A4: ~297mm x 210mm
    1: (1550, 1110),  # A3: ~420mm x 297mm
    2: (2230, 1570),  # A2: ~594mm x 420mm
    3: (3150, 2230),  # A1: ~841mm x 594mm
    4: (4460, 3150),  # A0: ~1189mm x 841mm
    # ANSI sizes (imperial)
    5: (950, 750),  # A: 9.5" x 7.5"
    6: (1500, 950),  # B: 15" x 9.5"
    7: (2000, 1500),  # C: 20" x 15"
    8: (3200, 2000),  # D: 32" x 20"
    9: (4200, 3200),  # E: 42" x 32"
    # Standard paper sizes
    10: (1100, 850),  # Letter: 11" x 8.5"
    11: (1400, 850),  # Legal: 14" x 8.5"
    12: (1700, 1100),  # Tabloid: 17" x 11"
    # OrCAD sizes
    13: (990, 790),  # OrCAD A
    14: (1540, 990),  # OrCAD B
    15: (2060, 1560),  # OrCAD C
    16: (3260, 2060),  # OrCAD D
    17: (4280, 3280),  # OrCAD E
}

# Sheet style descriptions (for title block "Size" field)
# Keyed by SheetStyle enum values (0-indexed)
SHEET_STYLE_DESCRIPTIONS: dict[int, str] = {
    0: "A4",
    1: "A3",
    2: "A2",
    3: "A1",
    4: "A0",
    5: "A",
    6: "B",
    7: "C",
    8: "D",
    9: "E",
    10: "Letter",
    11: "Legal",
    12: "Tabloid",
    13: "OrCAD A",
    14: "OrCAD B",
    15: "OrCAD C",
    16: "OrCAD D",
    17: "OrCAD E",
}

# Sheet zones (x_zones, y_zones, margin) for each SheetStyle, as Altium's
# fresh preferences define them (Altium's default preferences);
# Altium's document boundaries read them for every standard sheet.
# margin is in internal schematic units (10 mil per unit).
SHEET_ZONES: dict[int, tuple[int, int, int]] = {
    # ISO A-series
    0: (4, 4, 20),  # A4
    1: (8, 4, 20),  # A3
    2: (8, 4, 30),  # A2
    3: (12, 4, 30),  # A1
    4: (16, 4, 40),  # A0
    # ANSI sizes
    5: (4, 4, 20),  # A
    6: (6, 4, 20),  # B
    7: (6, 4, 30),  # C
    8: (8, 4, 30),  # D
    9: (16, 4, 40),  # E
    # Standard paper sizes
    10: (4, 4, 20),  # Letter
    11: (4, 4, 20),  # Legal
    12: (6, 4, 20),  # Tabloid
    # OrCAD sizes
    13: (4, 4, 20),  # OrCAD A
    14: (6, 4, 20),  # OrCAD B
    15: (6, 4, 30),  # OrCAD C
    16: (8, 4, 30),  # OrCAD D
    17: (16, 4, 40),  # OrCAD E
}

_MAX_SHEET_FONT_COUNT = 999
_TRACKING_FIELD_NAMES = {
    "releasevaultguid",
    "releaseitemguid",
    "itemrevisionguid",
    "propsvaultguid",
    "propsrevisionguid",
    "fileversioninfo",
}


class DocumentBorderStyle(IntEnum):
    """
    Title block style enum.

    Stored values:
    - 0: Standard Altium title block
    - 1: ANSI Y14.1 title block

    Note: Despite the enum name, this controls title block style, not border on/off.
    Border visibility is controlled by the separate 'border_on' property.
    """

    STANDARD = 0  # Default - Standard Altium title block
    ANSI = 1  # ANSI Y14.1 title block


class WorkspaceOrientation(IntEnum):
    """
    Sheet orientation.
    """

    LANDSCAPE = 0  # Default
    PORTRAIT = 1


class AltiumSchSheet(SchPrimitive):
    """
    Sheet properties record.

    Root container for schematic. Contains font table, grid settings,
    template references, and all sheet metadata.

    Complete sheet record implementation.
    """

    def __init__(self) -> None:
        super().__init__()

        # === Font Table ===
        self.font_id_count: int = 1
        # Fonts stored as dict: {font_id: {'name': str, 'size': int, 'rotation': int,
        #                                   'underline': bool, 'italic': bool, 'bold': bool, 'strikeout': bool}}
        # Default: Font 1 = Times New Roman 10pt (matches Altium File->New)
        self.fonts: dict[int, _FontSpec] = {
            1: {
                "name": "Times New Roman",
                "size": 10,
                "rotation": 0,
                "underline": False,
                "italic": False,
                "bold": False,
                "strikeout": False,
            }
        }

        # === Grid & Display Properties ===
        self.use_mbcs: bool = True
        self.is_boc: bool = True
        self.hot_spot_grid_on: bool = True
        self.hot_spot_grid_size: int = 4  # Internal units (8 / 2)
        self.hot_spot_grid_size_frac: int | None = (
            None  # Fractional sub-10000 precision
        )
        self.snap_grid_on: bool = True
        self.snap_grid_size: int = 10
        self.snap_grid_size_frac: int = 0
        self.visible_grid_on: bool = True
        self.visible_grid_size: int = 10
        self.visible_grid_size_frac: int = 0

        # === Sheet Style & Size ===
        self.sheet_style: int = SheetStyle.A
        self.system_font: int = 1
        self.document_border_style: int = DocumentBorderStyle.STANDARD
        self.workspace_orientation: int = WorkspaceOrientation.LANDSCAPE

        # === Border & Title Block ===
        self.border_on: bool = True
        self.title_block_on: bool = True

        # === Colors (Win32 BBGGRR format) ===
        self.color: int = 0  # Sheet border color (from preferences)
        self.area_color: int = SHEET_AREA_COLOR

        # === Sheet Numbering ===
        self.sheet_number_space_size: int = 12  # Range: 1-16
        self.sheet_number: int = 1

        # === Custom Sheet Size ===
        self.custom_x: int = 1500  # Default width
        self.custom_x_frac: int = 0
        self.custom_y: int = 950  # Default height
        self.custom_y_frac: int = 0
        self.use_custom_sheet: bool = False
        self.custom_x_zones: int = 6
        self.custom_y_zones: int = 4
        self.custom_margin_width: int = 20
        self.custom_margin_width_frac: int = 0

        # === Reference Zones ===
        self.reference_zones_on: bool = True
        self.reference_zone_style: int = 0  # eSheetReferenceZone_Default

        # === Template Graphics ===
        self.show_template_graphics: bool = False
        self.template_filename: str = ""
        self.template_vault_guid: str = ""
        self.template_item_guid: str = ""
        self.template_revision_guid: str = ""
        self.template_vault_hrid: str = ""
        self.template_revision_hrid: str = ""

        # === Display Unit ===
        self.display_unit: int = 0  # eMil after migration

        # === Version/Revision Tracking ===
        self.release_vault_guid: str = ""
        self.release_item_guid: str = ""
        self.item_revision_guid: str = ""
        self.props_vault_guid: str = ""
        self.props_revision_guid: str = ""
        self.file_version_info: str = ""

        self._dynamic_tracking_state: dict[str, tuple[str, bool, bool]] = {}
        self._ordinary_tracking_source: dict[str, str] = {}

        # === Additional Properties ===
        self.show_hidden_pins: bool = False

        # === Legacy/Document Properties (from older implementation) ===
        self.sheet_name: str = ""
        self.file_name: str = ""
        self.title: str = ""
        self.organization: str = ""
        self.revision: str = ""
        self.date: str = ""
        self._source_canonical_record: dict[str, Any] | None = None

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.SHEET

    @property
    def hot_spot_grid_size_mils(self) -> float:
        """
        Hot spot grid size in mils, combining base and fractional parts.

                Formula: hot_spot_grid_size + (hot_spot_grid_size_frac or 0) / 100000.0

                Note: This is a UI setting for snap grid, not used in SVG rendering.

                Single source of truth for the combined grid-size value.
        """
        frac = self.hot_spot_grid_size_frac or 0
        return (self.hot_spot_grid_size + frac / 100000.0) * 10.0

    @hot_spot_grid_size_mils.setter
    def hot_spot_grid_size_mils(self, value: float) -> None:
        """
        Set hot spot grid size from mils value, decomposing to base + frac.
        """
        if not math.isfinite(value):
            raise ValueError("HotSpotGridSize requires a finite value")
        internal = int(round(value * 10000))
        if not -(1 << 31) <= internal <= (1 << 31) - 1:
            raise ValueError(
                "HotSpotGridSize exceeds the signed 32-bit coordinate range"
            )
        self.hot_spot_grid_size, self.hot_spot_grid_size_frac = (
            _split_record_coordinate(internal)
        )

    def parse_from_record(
        self,
        record: dict[str, Any],
        font_manager: FontIDManager | None = None,
    ) -> None:
        super().parse_from_record(record, font_manager)
        r = self._record  # Case-insensitive view

        # Store raw record for round-trip preservation
        self._raw_record = record.copy()

        # === Font Table ===
        self._parse_font_table(r)

        # === Grid & Display Properties ===
        self.use_mbcs = parse_bool(r.get("UseMBCS", True))
        self.is_boc = parse_bool(r.get("IsBOC", False))
        self.hot_spot_grid_on = parse_bool(r.get("HotSpotGridOn", False))
        serializer = AltiumSerializer()
        self.hot_spot_grid_size, hot_spot_fraction, _ = serializer.read_coord(
            r, "HotSpotGridSize"
        )
        self.hot_spot_grid_size_frac = hot_spot_fraction
        self.snap_grid_on = parse_bool(r.get("SnapGridOn", False))
        self.snap_grid_size, self.snap_grid_size_frac, _ = serializer.read_coord(
            r, "SnapGridSize"
        )
        self.visible_grid_on = parse_bool(r.get("VisibleGridOn", False))
        self.visible_grid_size, self.visible_grid_size_frac, _ = serializer.read_coord(
            r, "VisibleGridSize"
        )

        # === Sheet Style & Size ===
        # Altium's sheet import reads these bytes with the byte read:
        # text int.TryParse rejects reads 0.
        self.sheet_style = _read_param_int(r.get("SheetStyle", 0), 0)
        validate_record_enum_value("SheetStyle", self.sheet_style, 255)
        raw_system_font, _ = serializer.read_font_id(r, "SystemFont", default=1)
        self.system_font = (
            raw_system_font if 1 <= raw_system_font <= self.font_id_count else 1
        )
        self.document_border_style = _read_param_int(r.get("DocumentBorderStyle", 0), 0)
        validate_record_enum_value(
            "DocumentBorderStyle", self.document_border_style, 255
        )
        self.workspace_orientation = _read_param_int(
            r.get("WorkspaceOrientation", 0), 0
        )
        validate_record_enum_value(
            "WorkspaceOrientation", self.workspace_orientation, 255
        )

        # === Border & Title Block ===
        self.border_on = parse_bool(r.get("BorderOn", False))
        self.title_block_on = parse_bool(r.get("TitleBlockOn", False))

        # === Colors ===
        color, _ = serializer.read_color(r, "Color", default=0)
        area_color, _ = serializer.read_color(r, "AreaColor", default=0)
        self.color = color if color is not None else 0
        self.area_color = area_color if area_color is not None else 0

        # === Sheet Numbering ===
        self.sheet_number_space_size = 12
        # Altium's document import never reads SheetNumber; unreadable text keeps 1.
        self.sheet_number = _read_param_int(r.get("SheetNumber", 1), 1)

        # === Custom Sheet Size ===
        self.custom_x, self.custom_x_frac, _ = serializer.read_coord(r, "CustomX")
        self.custom_y, self.custom_y_frac, _ = serializer.read_coord(r, "CustomY")
        self.use_custom_sheet = parse_bool(r.get("UseCustomSheet", False))
        # Track presence: native exports 0 for missing fields, but Altium defaults are 6, 4, 20
        # We need to match native export behavior: only write if present in original
        self._has_custom_x_zones = "CustomXZones" in record or "CUSTOMXZONES" in record
        self._has_custom_y_zones = "CustomYZones" in record or "CUSTOMYZONES" in record
        self._has_custom_margin_width = (
            "CustomMarginWidth" in record or "CUSTOMMARGINWIDTH" in record
        )
        self.custom_x_zones, _ = serializer.read_int(r, "CustomXZones", default=0)
        self.custom_y_zones, _ = serializer.read_int(r, "CustomYZones", default=0)
        (
            self.custom_margin_width,
            self.custom_margin_width_frac,
            _,
        ) = serializer.read_coord(r, "CustomMarginWidth")

        # === Reference Zones ===
        # NOTE: ReferenceZonesOn is INVERTED when stored in file
        # When reading, we need to invert it back
        raw_ref_zones = r.get("ReferenceZonesOn")
        self.reference_zones_on = (
            not parse_bool(raw_ref_zones) if raw_ref_zones is not None else True
        )
        self.reference_zone_style = _read_byte_with_default(r, "ReferenceZoneStyle", 0)

        # === Template Graphics ===
        self.show_template_graphics = parse_bool(r.get("ShowTemplateGraphics", False))
        self.template_filename = r.get("TemplateFileName", "")
        self.template_vault_guid = r.get("TemplateVaultGUID", "")
        self.template_item_guid = r.get("TemplateItemGUID", "")
        self.template_revision_guid = r.get("TemplateRevisionGUID", "")
        self.template_vault_hrid = r.get("TemplateVaultHRID", "")
        self.template_revision_hrid = r.get("TemplateRevisionHRID", "")

        # === Display Unit ===
        raw_display_unit = _read_byte_with_default(r, "Display_Unit", 0)
        self.display_unit = _migrate_display_unit(raw_display_unit)
        self._normalize_legacy_hot_spot_grid()

        # === Version/Revision Tracking ===
        self._parse_tracking_fields(record, r)

        # === Additional Properties ===
        self.show_hidden_pins = parse_bool(r.get("ShowHiddenPins", False))

        # === Legacy/Document Properties ===
        self.sheet_name = r.get("SheetName", "")
        self.file_name = r.get("FileName", "")
        self.title = r.get("Title", "")
        self.organization = r.get("Organization", "")
        self.revision = r.get("Revision", "")
        self.date = r.get("Date", "")
        self._source_canonical_record = self._canonical_record(
            validate_authored_values=False
        )

    def _normalize_legacy_hot_spot_grid(self) -> None:
        combined = self.hot_spot_grid_size * 100_000 + (
            self.hot_spot_grid_size_frac or 0
        )
        if combined not in {800_000, 1_000_000}:
            return
        normalized = 400_000 if self.display_unit == 0 else 787_402
        self.hot_spot_grid_size, self.hot_spot_grid_size_frac = (
            _split_record_coordinate(normalized)
        )

    def _parse_font_table(self, fields: CaseInsensitiveDict) -> None:
        # Altium's font table import reads FontIdCount with Altium's short-integer
        # import (the short-integer read: text int.TryParse rejects reads 0, then an
        # unchecked short cast); a count of 0 or less imports no fonts.
        self.font_id_count = max(0, read_dotnet_short(fields.get("FontIdCount", 0)))
        if self.font_id_count > _MAX_SHEET_FONT_COUNT:
            raise ValueError(
                f"FontIdCount must be between 0 and {_MAX_SHEET_FONT_COUNT}"
            )
        self.fonts = {
            font_id: self._parse_font(fields, font_id)
            for font_id in range(1, self.font_id_count + 1)
        }

    @staticmethod
    def _parse_font(fields: CaseInsensitiveDict, font_id: int) -> _FontSpec:
        def value(name: str, default: object) -> object:
            return fields.get(f"{name}{font_id}", default)

        font_name = str(value("FontName", ""))
        return {
            "name": font_name or "Times New Roman",
            # the short-integer read: unreadable text reads 0; a value wraps to 16 bits.
            "size": read_dotnet_short(value("Size", 0)),
            "rotation": read_dotnet_short(value("Rotation", 0)),
            "underline": parse_bool(value("Underline", False)),
            "italic": parse_bool(value("Italic", False)),
            "bold": parse_bool(value("Bold", False)),
            "strikeout": parse_bool(value("StrikeOut", False)),
        }

    def _parse_tracking_fields(
        self, record: dict[str, object], fields: CaseInsensitiveDict
    ) -> None:
        serializer = AltiumSerializer()
        self._dynamic_tracking_state = {}
        for field_name, attribute_name in (
            ("ReleaseVaultGUID", "release_vault_guid"),
            ("ReleaseItemGUID", "release_item_guid"),
            ("ItemRevisionGUID", "item_revision_guid"),
            ("FileVersionInfo", "file_version_info"),
        ):
            value, was_present, used_utf8 = read_dynamic_string_field(
                serializer, record, fields, field_name, default=""
            )
            setattr(self, attribute_name, value)
            self._dynamic_tracking_state[field_name] = (
                value,
                was_present,
                used_utf8,
            )
        self.props_vault_guid = str(fields.get("PropsVaultGUID", ""))
        self.props_revision_guid = str(fields.get("PropsRevisionGUID", ""))
        self._ordinary_tracking_source = {
            "PropsVaultGUID": self.props_vault_guid,
            "PropsRevisionGUID": self.props_revision_guid,
        }

    def serialize_to_record(self) -> dict[str, Any]:
        # IMPORTANT: Sheet record should NOT have OWNERINDEX, OWNERPARTID,
        # UNIQUEID, or INDEXINSHEET fields. These are primitive fields that only apply
        # to child objects, not the root Sheet object.
        # Therefore, we do NOT call super().serialize_to_record() here.

        canonical = self._canonical_record()
        if self._raw_record is None:
            return canonical
        source = self._source_canonical_record
        if source is None or (
            source == canonical and not self._tracking_fields_changed()
        ):
            return self._raw_record.copy()
        record = self._merge_changed_fields(self._raw_record, source, canonical)
        self._write_changed_tracking_fields(record)
        return record

    def _canonical_record(
        self, *, validate_authored_values: bool = True
    ) -> dict[str, object]:
        if validate_authored_values:
            self._validate_authored_enum_values()
        record: dict[str, Any] = {"RECORD": str(self.record_type.value)}
        self._serialize_font_table(record)
        self._serialize_document_prefix(record)
        self._serialize_custom_sheet_fields(record)
        self._serialize_template_fields(record)
        record["Display_Unit"] = str(self.display_unit)
        if self.reference_zone_style != 0:
            record["ReferenceZoneStyle"] = str(self.reference_zone_style)
        self._serialize_tracking_fields(record)
        return record

    def _validate_authored_enum_values(self) -> None:
        source = self._source_canonical_record
        for field, value, maximum in (
            ("SheetStyle", int(self.sheet_style), 17),
            ("DocumentBorderStyle", int(self.document_border_style), 1),
            ("WorkspaceOrientation", int(self.workspace_orientation), 1),
            ("Display_Unit", int(self.display_unit), 1),
            ("ReferenceZoneStyle", int(self.reference_zone_style), 1),
        ):
            if source is not None and value == int(source.get(field, 0)):
                continue
            validate_record_enum_value(field, value, maximum)

    @staticmethod
    def _normalized_field_name(name: str) -> str:
        return "".join(character.lower() for character in name if character.isalnum())

    @classmethod
    def _merge_changed_fields(
        cls,
        raw: dict[str, object],
        source: dict[str, object],
        current: dict[str, object],
    ) -> dict[str, object]:
        record = raw.copy()
        ordered_keys = list(current)
        ordered_keys.extend(key for key in source if key not in current)
        for key in ordered_keys:
            cls._merge_changed_field(record, source, current, key)
        return record

    @classmethod
    def _merge_changed_field(
        cls,
        record: dict[str, object],
        source: dict[str, object],
        current: dict[str, object],
        key: str,
    ) -> None:
        if key.lower() in _TRACKING_FIELD_NAMES:
            return
        if cls._field_state_is_unchanged(source, current, key):
            return
        existing = cls._matching_raw_field(record, key)
        if key not in current:
            if existing is not None:
                record.pop(existing)
            return
        if key == "Display_Unit" and existing is not None:
            record.pop(existing)
            existing = None
        record[existing or key] = current[key]

    @staticmethod
    def _field_state_is_unchanged(
        source: dict[str, object], current: dict[str, object], key: str
    ) -> bool:
        return source.get(key) == current.get(key) and (key in source) == (
            key in current
        )

    @classmethod
    def _matching_raw_field(cls, record: dict[str, object], key: str) -> str | None:
        normalized = cls._normalized_field_name(key)
        return next(
            (
                candidate
                for candidate in record
                if cls._normalized_field_name(candidate) == normalized
                and not candidate.lower().startswith("%utf8%")
            ),
            None,
        )

    def _serialize_font_table(self, record: dict[str, Any]) -> None:
        # === Font Table ===
        if not 0 <= self.font_id_count <= _MAX_SHEET_FONT_COUNT:
            raise ValueError(
                f"FontIdCount must be between 0 and {_MAX_SHEET_FONT_COUNT}"
            )
        if self.font_id_count != 0:
            record["FontIdCount"] = str(self.font_id_count)
        for font_id, font_data in self.fonts.items():
            record.update(self._serialized_font(font_id, font_data))

    @staticmethod
    def _serialized_font(font_id: int, font: _FontSpec) -> dict[str, str]:
        result = {
            f"{name}{font_id}": str(value)
            for name, value in (
                ("Size", int(font.get("size", 0))),
                ("Rotation", int(font.get("rotation", 0))),
            )
            if value != 0
        }
        result.update(
            {
                f"{name}{font_id}": "T"
                for name, value in (
                    ("Underline", bool(font.get("underline", False))),
                    ("Italic", bool(font.get("italic", False))),
                    ("Bold", bool(font.get("bold", False))),
                    ("StrikeOut", bool(font.get("strikeout", False))),
                )
                if value
            }
        )
        name = str(font.get("name", ""))
        if name:
            result[f"FontName{font_id}"] = name
        return result

    def _serialize_document_prefix(self, record: dict[str, object]) -> None:
        serializer = AltiumSerializer()
        record["UseMBCS"] = "T"
        record["IsBOC"] = "T"
        self._write_true_fields(record, (("HotSpotGridOn", self.hot_spot_grid_on),))
        self._write_coordinate_field(
            record,
            "HotSpotGridSize",
            self.hot_spot_grid_size,
            self.hot_spot_grid_size_frac or 0,
        )
        self._write_nonzero_fields(record, (("SheetStyle", self.sheet_style),))
        if self.system_font != 0:
            serializer.write_font_id(record, "SystemFont", self.system_font)
        self._write_nonzero_fields(
            record,
            (
                ("DocumentBorderStyle", self.document_border_style),
                ("WorkspaceOrientation", self.workspace_orientation),
            ),
        )
        self._write_true_fields(
            record,
            (("BorderOn", self.border_on), ("TitleBlockOn", self.title_block_on)),
        )
        if self.sheet_number_space_size != 0:
            serializer.write_int(
                record, "SheetNumberSpaceSize", self.sheet_number_space_size, force=True
            )
        if self.color != 0:
            serializer.write_color(record, "Color", self.color, force=True)
        if self.area_color != 0:
            serializer.write_color(record, "AreaColor", self.area_color, force=True)
        self._write_true_fields(record, (("SnapGridOn", self.snap_grid_on),))
        self._write_coordinate_field(
            record, "SnapGridSize", self.snap_grid_size, self.snap_grid_size_frac
        )
        self._write_true_fields(record, (("VisibleGridOn", self.visible_grid_on),))
        self._write_coordinate_field(
            record,
            "VisibleGridSize",
            self.visible_grid_size,
            self.visible_grid_size_frac,
        )

    @staticmethod
    def _write_true_fields(
        record: dict[str, object], fields: tuple[tuple[str, bool], ...]
    ) -> None:
        record.update({name: "T" for name, enabled in fields if enabled})

    @staticmethod
    def _write_nonzero_fields(
        record: dict[str, object], fields: tuple[tuple[str, int], ...]
    ) -> None:
        record.update({name: str(value) for name, value in fields if value != 0})

    @staticmethod
    def _write_coordinate_field(
        record: dict[str, object], name: str, whole: int, fraction: int
    ) -> None:
        if whole != 0 or fraction != 0:
            AltiumSerializer().write_coord(
                record,
                name,
                "",
                whole,
                fraction,
                force=True,
            )

    def _serialize_custom_sheet_fields(self, record: dict[str, Any]) -> None:
        serializer = AltiumSerializer()
        # === Custom Sheet Size ===
        self._write_coordinate_field(
            record, "CustomX", self.custom_x, self.custom_x_frac
        )
        self._write_coordinate_field(
            record, "CustomY", self.custom_y, self.custom_y_frac
        )
        record.update(
            {
                name: "T"
                for name, enabled in (
                    ("UseCustomSheet", self.use_custom_sheet),
                    ("ShowHiddenPins", self.show_hidden_pins),
                    ("ReferenceZonesOn", not self.reference_zones_on),
                )
                if enabled
            }
        )
        for name, value, fraction, was_present in (
            (
                "CustomXZones",
                self.custom_x_zones,
                0,
                getattr(self, "_has_custom_x_zones", False),
            ),
            (
                "CustomYZones",
                self.custom_y_zones,
                0,
                getattr(self, "_has_custom_y_zones", False),
            ),
            (
                "CustomMarginWidth",
                self.custom_margin_width,
                self.custom_margin_width_frac,
                getattr(self, "_has_custom_margin_width", False),
            ),
        ):
            if fraction != 0:
                self._write_coordinate_field(record, name, value, fraction)
            elif was_present or value != 0:
                if name in {"CustomXZones", "CustomYZones"}:
                    serializer.write_int(record, name, value, force=True)
                else:
                    record[name] = str(value)

    def _serialize_template_fields(self, record: dict[str, object]) -> None:
        if self.show_template_graphics:
            record["ShowTemplateGraphics"] = "T"
        if self.template_filename:
            record["TemplateFileName"] = self.template_filename
        if self.template_vault_guid:
            record["TemplateVaultGUID"] = self.template_vault_guid
        if self.template_item_guid:
            record["TemplateItemGUID"] = self.template_item_guid
        if self.template_revision_guid:
            record["TemplateRevisionGUID"] = self.template_revision_guid
        if self.template_vault_hrid:
            record["TemplateVaultHRID"] = self.template_vault_hrid
        if self.template_revision_hrid:
            record["TemplateRevisionHRID"] = self.template_revision_hrid

    def _serialize_tracking_fields(self, record: dict[str, object]) -> None:
        serializer = AltiumSerializer()
        for field_name, attribute_name in (
            ("ReleaseVaultGUID", "release_vault_guid"),
            ("ReleaseItemGUID", "release_item_guid"),
            ("ItemRevisionGUID", "item_revision_guid"),
        ):
            value = str(getattr(self, attribute_name))
            if value:
                serializer.write_str(record, field_name, value, None)
        for field_name, attribute_name in (
            ("PropsVaultGUID", "props_vault_guid"),
            ("PropsRevisionGUID", "props_revision_guid"),
            ("FileVersionInfo", "file_version_info"),
        ):
            value = str(getattr(self, attribute_name))
            if value:
                serializer.write_str(record, field_name, value, None)

    def _tracking_fields_changed(self) -> bool:
        for field_name, attribute_name in (
            ("ReleaseVaultGUID", "release_vault_guid"),
            ("ReleaseItemGUID", "release_item_guid"),
            ("ItemRevisionGUID", "item_revision_guid"),
            ("FileVersionInfo", "file_version_info"),
        ):
            source_value = self._dynamic_tracking_state.get(
                field_name, ("", False, False)
            )[0]
            if str(getattr(self, attribute_name)) != source_value:
                return True
        return any(
            str(getattr(self, attribute_name))
            != self._ordinary_tracking_source.get(field_name, "")
            for field_name, attribute_name in (
                ("PropsVaultGUID", "props_vault_guid"),
                ("PropsRevisionGUID", "props_revision_guid"),
            )
        )

    def _write_changed_tracking_fields(self, record: dict[str, object]) -> None:
        serializer = AltiumSerializer()
        for field_name, attribute_name in (
            ("ReleaseVaultGUID", "release_vault_guid"),
            ("ReleaseItemGUID", "release_item_guid"),
            ("ItemRevisionGUID", "item_revision_guid"),
            ("FileVersionInfo", "file_version_info"),
        ):
            source_value, was_present, used_utf8 = self._dynamic_tracking_state.get(
                field_name, ("", False, False)
            )
            value = str(getattr(self, attribute_name))
            if value == source_value:
                continue
            write_dynamic_string_field(
                serializer,
                record,
                field_name,
                value,
                raw_record=self._raw_record,
                used_utf8_sidecar=used_utf8,
                was_present=was_present,
                force=True,
            )
        for field_name, attribute_name in (
            ("PropsVaultGUID", "props_vault_guid"),
            ("PropsRevisionGUID", "props_revision_guid"),
        ):
            source_value = self._ordinary_tracking_source.get(field_name, "")
            value = str(getattr(self, attribute_name))
            if value == source_value:
                continue
            for key in tuple(record):
                if key.lower() == f"%utf8%{field_name}".lower():
                    record.pop(key)
            if value:
                serializer.write_str(
                    record,
                    field_name,
                    value,
                    self._raw_record,
                    force=True,
                )
            else:
                serializer.remove_field(record, field_name)

    def clear_template_references(self) -> None:
        """
        Clear all template-related properties.

        Call this when removing sheet/template images to prevent
        Altium from trying to load a missing template.
        """
        self.show_template_graphics = False
        self.template_filename = ""
        self.template_vault_guid = ""
        self.template_item_guid = ""
        self.template_revision_guid = ""
        self.template_vault_hrid = ""
        self.template_revision_hrid = ""

    def __repr__(self) -> str:
        return (
            f"<AltiumSchSheet style={self.sheet_style} "
            f"custom={self.use_custom_sheet} "
            f"border={self.border_on} "
            f"fonts={self.font_id_count}>"
        )

    # =========================================================================
    # SVG RENDERING
    # =========================================================================

    def get_sheet_size_units(self) -> tuple[float, float]:
        """
        Get sheet dimensions in internal schematic document units.

        One stored sheet unit equals 10 mils.

        Returns:
            (width, height) in document units
        """
        if self.use_custom_sheet:
            width = self.custom_x + self.custom_x_frac / 100_000.0
            height = self.custom_y + self.custom_y_frac / 100_000.0
        else:
            size = SHEET_SIZES.get(self.sheet_style, (1000, 800))
            width = int(size[0])
            height = int(size[1])

        if self.workspace_orientation == WorkspaceOrientation.PORTRAIT:
            return (height, width)
        return (width, height)

    def get_sheet_size_mils(self) -> tuple[float, float]:
        """
        Get sheet dimensions in mils.

        Custom and standard sheet dimensions are stored in internal schematic
        units, where one stored unit equals 10 mils. This helper exposes the
        public mil-based contract.

        Returns:
            (width, height) in mils
        """
        width, height = self.get_sheet_size_units()
        return (width * 10, height * 10)

    def get_margin_units(self) -> float:
        """
        Get sheet margin in internal schematic document units.

        Returns:
            Margin in document units
        """
        if self.use_custom_sheet:
            return self.custom_margin_width + self.custom_margin_width_frac / 100_000.0

        zones = SHEET_ZONES.get(self.sheet_style, (6, 4, 20))
        return int(zones[2])

    def get_margin_mils(self) -> float:
        """
        Get sheet margin in mils.

        For custom sheets, uses `custom_margin_width`.
        For standard sheets, uses the margin from `SHEET_ZONES`.

        Both are stored in internal schematic units and converted here to mils.

        Returns:
            Margin in mils
        """
        return self.get_margin_units() * 10

    def get_style_description(self) -> str:
        """
        Get sheet style description for title block.
        """
        return SHEET_STYLE_DESCRIPTIONS.get(self.sheet_style, "Custom")

    def get_system_font(self) -> tuple[str, int]:
        """
        Get the system font name and size from the font table.

        Altium uses the SystemFont property to index into the font table
        for reference zones and other document-level text.

        Returns:
            (font_name, font_size) tuple
        """
        font_id = self.system_font
        if font_id in self.fonts:
            font_data = self.fonts[font_id]
            return (font_data.get("name", "Times New Roman"), font_data.get("size", 10))
        # Default fallback
        return ("Times New Roman", 10)
