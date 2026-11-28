"""Schematic record model for SchRecordType.PIN."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from struct import pack
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .altium_font_manager import FontIDManager

from .altium_sch_enums import (
    IEEE_SYMBOL_NAMES,
    PIN_ELECTRICAL_NAMES,
    ROTATION_NAMES,
    IeeeSymbol,
    PinElectrical,
    PinItemMode,
    PinOrientation,
    PinTextAnchor,
    PinTextRotation,
    Rotation90,
    StdLogicState,
    SymbolLineWidth,
)
from .altium_common_enums import _byte_enum_or_raw_int, _named_byte_enum_value
from .altium_record_types import (
    saved_byte_enum,
    MAX_INDEXED_ITEMS_PER_RECORD,
    CoordPoint,
    SchPrimitive,
    SchRecordType,
    color_to_hex,
    parse_bool,
)
from .altium_sch_compact_acp import decode_compact_acp
from .altium_text_codec import encode_altium_ansi_best_fit
from ._sch_paint_source_context import _PaintSourceContext
from ._sch_native_text import _format_pin_rotation_number
from .altium_serializer import (
    try_parse_dotnet_integer,
    AltiumSerializer,
    read_dynamic_string_field,
    write_dynamic_string_field,
)
from .altium_text_metrics import (
    _measure_managed_gdi_typographic_bounds,
    measure_text_width,
)
from .altium_ttf_metrics import get_font_factor

_SVG_NUMBER_PATTERN = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"


def _rotate_managed_text_baseline(
    baseline_x: float,
    baseline_y: float,
    baseline_step: float,
    rotation: float,
) -> tuple[float, float]:
    """Apply RotateLocAroundPoint in the same operation order as managed code."""
    point_x = baseline_x
    point_y = baseline_y - baseline_step
    if rotation == 0.0:
        return (point_x, point_y)
    angle = math.radians(math.fmod(rotation, 360.0))
    cosine = math.cos(angle)
    sine = math.sin(angle)
    return (
        cosine * (point_x - baseline_x) - sine * (point_y - baseline_y) + baseline_x,
        sine * (point_x - baseline_x) + cosine * (point_y - baseline_y) + baseline_y,
    )


def _managed_pin_text_alignment(
    role: str,
    orientation: Rotation90,
    text_is_rotated: bool,
) -> tuple[float, bool]:
    """Return Altium's text alignment's horizontal factor and Bottom flag."""
    orientation_is_vertical = orientation in (Rotation90.DEG_90, Rotation90.DEG_270)
    relative = text_is_rotated ^ orientation_is_vertical
    if role == "name":
        horizontal_factor = (
            0.5
            if relative
            else float(orientation in (Rotation90.DEG_0, Rotation90.DEG_90))
        )
        bottom = not (
            relative and orientation in (Rotation90.DEG_90, Rotation90.DEG_180)
        )
        return (horizontal_factor, bottom)
    bottom = not relative or orientation in (Rotation90.DEG_90, Rotation90.DEG_180)
    right = not (relative and not orientation_is_vertical) and (
        relative or orientation in (Rotation90.DEG_180, Rotation90.DEG_270)
    )
    return (float(right), bottom)


def _managed_aligned_rotated_anchor(
    ideal_x: float,
    ideal_y: float,
    *,
    width: float,
    height: float,
    horizontal_factor: float,
    bottom: bool,
    rotation: float,
) -> tuple[float, float]:
    """Reconstruct the integer source anchor and apply managed alignment/rotation."""
    offset_x = -width * horizontal_factor
    offset_y = -height if bottom else 0.0
    rotated_offset_x, rotated_offset_y = _rotate_managed_text_baseline(
        0.0,
        0.0,
        -offset_y,
        rotation,
    )
    if offset_x:
        angle = math.radians(math.fmod(rotation, 360.0))
        rotated_offset_x += math.cos(angle) * offset_x
        rotated_offset_y += math.sin(angle) * offset_x
    origin_x = round((ideal_x - rotated_offset_x) * 100_000.0) / 100_000.0
    origin_y = round((ideal_y - rotated_offset_y) * 100_000.0) / 100_000.0
    angle = math.radians(math.fmod(rotation, 360.0))
    cosine = math.cos(angle)
    sine = math.sin(angle)
    return (
        cosine * offset_x - sine * offset_y + origin_x,
        sine * offset_x + cosine * offset_y + origin_y,
    )


def _get_case_insensitive(
    record: dict[str, object],
    key: str,
    default: object | None = None,
) -> object | None:
    """
    Get value from record with case-insensitive key lookup.

        Altium files may have UPPERCASE keys (older exports) or MixedCase keys
        (newer exports). This function tries both variants.

        Args:
           record: Dictionary to search
            key: Key in MixedCase format (e.g., 'Location.X')
            default: Default value if key not found

        Returns:
            Value from record or default
    """
    # Try exact match first (most common)
    if key in record:
        return record[key]
    normalized = key.casefold()
    for actual_key, value in record.items():
        if actual_key.casefold() == normalized:
            return value
    return default


def _coerce_case_insensitive_int(value: object | None, default: int = 0) -> int:
    if value is None:
        return default
    if isinstance(value, int | float):
        return int(value)
    if not isinstance(value, str):
        return default
    # Altium's pin import reads text through int.TryParse; text it
    # rejects reads 0 (Altium's integer, short-integer and byte reads).
    parsed = try_parse_dotnet_integer(value, -(1 << 63), (1 << 63) - 1)
    return 0 if parsed is None else parsed


class _FoldedRecordView:
    """
    Casefolded first-match index over one record for repeated field reads.

    Lookups mirror _get_case_insensitive / _has_case_insensitive exactly: an
    exact (record-native) hit wins, then the first case-insensitive match in
    record iteration order. Build only after record mutation is finished; the
    index does not track later changes.
    """

    __slots__ = ("record", "folded")

    def __init__(self, record: dict[str, object]) -> None:
        self.record = record
        folded: dict[str, object] = {}
        for actual_key, value in record.items():
            folded.setdefault(actual_key.casefold(), value)
        self.folded = folded

    def has(self, key: str) -> bool:
        return key in self.record or key.casefold() in self.folded

    def get(self, key: str, default: object | None = None) -> object | None:
        record = self.record
        if key in record:
            return record[key]
        return self.folded.get(key.casefold(), default)

    def get_int(self, key: str, default: int = 0) -> int:
        return _coerce_case_insensitive_int(self.get(key, default), default)

    def get_str(self, key: str, default: str = "") -> str:
        value = self.get(key, default)
        return default if value is None else str(value)


def _remove_case_insensitive(record: dict[str, object], *fields: str) -> None:
    normalized_fields = {field.casefold() for field in fields}
    for key in tuple(record):
        if key.casefold() in normalized_fields:
            record.pop(key)


def _is_indexed_field(key: str, prefix: str) -> bool:
    normalized_key = key.casefold()
    normalized_prefix = prefix.casefold()
    if not normalized_key.startswith(normalized_prefix):
        return False
    suffix = normalized_key[len(normalized_prefix) :]
    return bool(suffix) and suffix.isascii() and suffix.isdigit()


def _import_pin_electrical(value: int) -> PinElectrical:
    """Apply the V5 byte range and undefined-value normalization contract."""
    if not 0 <= value <= 0xFF:
        raise ValueError("Electrical must fit an unsigned byte")
    if value > PinElectrical.POWER.value:
        return PinElectrical.IO
    return PinElectrical(value)


def _binary_coord_whole(whole: int, fraction: int) -> int:
    total = whole * 100000 + fraction
    magnitude = abs(total) // 100000
    return -magnitude if total < 0 else magnitude


def _split_coord_truncating_toward_zero(total: int) -> tuple[int, int]:
    whole = abs(total) // 100000
    if total < 0:
        whole = -whole
    return whole, total - whole * 100000


def _format_pin_delay(value: float) -> str:
    if not math.isfinite(value):
        raise ValueError("PinPropagationDelay must be finite")
    mantissa, exponent = f"{value:.6E}".split("E", maxsplit=1)
    return f"{mantissa}E{int(exponent):+04d}"


def _parse_pin_delay(value: object) -> float:
    if not isinstance(value, int | float | str):
        raise ValueError("PinPropagationDelay must be numeric")
    parsed = float(value or 0.0)
    if not math.isfinite(parsed):
        raise ValueError("PinPropagationDelay must be finite")
    return parsed


def _checked_unsigned(value: int, maximum: int, field: str) -> int:
    if not 0 <= value <= maximum:
        raise ValueError(f"{field} must be in 0..={maximum}")
    return value


def _checked_u8(value: int, field: str) -> int:
    if not 0 <= value <= 0xFF:
        raise ValueError(f"{field} must fit an unsigned byte")
    return value


def _checked_i16(value: int, field: str) -> int:
    if not -(1 << 15) <= value < (1 << 15):
        raise ValueError(f"{field} must fit a signed 16-bit field")
    return value


_INT32_MAX = (1 << 31) - 1


def _checked_i32(value: int, field: str) -> int:
    if not -(1 << 31) <= value < (1 << 31):
        raise ValueError(f"{field} must fit a signed 32-bit field")
    return value


def _folded_validated_int(
    record: dict[str, object],
    folded: dict[str, object],
    field: str,
) -> int | None:
    """
    Coerced int for a present field, or None when the field is absent.

    Present fields never yield None: a stored None coerces to the 0 default,
    matching _get_case_insensitive_int. Exact keys win over the first
    case-insensitive match, matching _get_case_insensitive.
    """
    if field in record:
        return _coerce_case_insensitive_int(record[field])
    normalized = field.casefold()
    if normalized not in folded:
        return None
    return _coerce_case_insensitive_int(folded[normalized])


def _validate_pin_text_numeric_fields(view: _FoldedRecordView) -> None:
    record = view.record
    field_groups = (
        (
            (
                "OwnerIndex",
                "Location.X_Frac",
                "Location.Y_Frac",
                "PinLength_Frac",
                "PinPackageLength_Frac",
                "Name_CustomPosition_Margin_Frac",
                "Name_CustomPosition_VerticalMargin_Frac",
                "Designator_CustomPosition_Margin_Frac",
                "Designator_CustomPosition_VerticalMargin_Frac",
            ),
            _checked_i32,
        ),
        (
            (
                "OwnerPartId",
                "PinLength",
                "Location.X",
                "Location.Y",
                "PinPackageLength",
                "Name_CustomPosition_Margin",
                "Name_CustomPosition_VerticalMargin",
                "Name_CustomFontID",
                "Designator_CustomPosition_Margin",
                "Designator_CustomPosition_VerticalMargin",
                "Designator_CustomFontID",
            ),
            _checked_i16,
        ),
    )
    # The shared casefolded first-value view replaces a full key scan per
    # checked field while keeping the first match like the scan it replaces.
    folded = view.folded
    for fields, validator in field_groups:
        for field in fields:
            present = _folded_validated_int(record, folded, field)
            if present is not None:
                validator(present, field)
    for field in (
        "OwnerPartDisplayMode",
        "FormalType",
        "Electrical",
        "PinConglomerate",
        "SymBol_InnerEdge",
        "SymBol_OuterEdge",
        "SymBol_Inner",
        "SymBol_Outer",
        "SymBol_LineWidth",
        "PinName_PositionConglomerate",
        "PinDesignator_PositionConglomerate",
    ):
        present = _folded_validated_int(record, folded, field)
        if present is not None:
            _checked_u8(present, field)
    color = _folded_validated_int(record, folded, "Color")
    if color is not None:
        _checked_unsigned(color, 0xFFFF_FFFF, "Color")
    for field in ("Name_CustomColor", "Designator_CustomColor"):
        present = _folded_validated_int(record, folded, field)
        if present is not None:
            _checked_unsigned(present, 0x7FFF_FFFF, field)


_BINARY_STRING_UNITS = 254


def _first_utf16_units(value: str, count: int) -> str:
    """The first ``count`` UTF-16 units of ``value``, as .NET ``text[..count]``."""
    # codec: UTF-16 code units; a cut pair leaves a lone surrogate, as in .NET
    units = value.encode("utf-16-le", "surrogatepass")
    if len(units) <= count * 2:
        return value
    # codec: the kept UTF-16 units back to text, a lone surrogate included
    return units[: count * 2].decode("utf-16-le", "surrogatepass")


def _append_pascal_cp1252(data: bytearray, value: str, field: str) -> None:
    """
    Write a binary pin string as Altium's dynamic-string writer does.

    In binary mode it keeps the first 254 UTF-16 units and writes their
    Windows-1252 best-fit bytes after a one-byte length
    (Altium's string writer); PinWideText keeps the full text.
    """
    encoded = encode_altium_ansi_best_fit(
        _first_utf16_units(value, _BINARY_STRING_UNITS)
    )
    if len(encoded) > 0xFF:
        raise ValueError(f"{field} must contain at most 255 encoded bytes")
    data.append(len(encoded))
    data.extend(encoded)


@dataclass(slots=True)
class _BinaryPinCursor:
    data: bytes
    offset: int = 0

    def take(self, size: int, field: str) -> bytes:
        end = self.offset + size
        if end > len(self.data):
            available = max(0, len(self.data) - self.offset)
            raise ValueError(
                f"PIN binary field {field} truncated at offset {self.offset}: "
                f"need {size} bytes, have {available}"
            )
        value = self.data[self.offset : end]
        self.offset = end
        return value

    def read_u8(self, field: str) -> int:
        return self.take(1, field)[0]

    def read_i32(self, field: str) -> int:
        return int.from_bytes(self.take(4, field), "little", signed=True)

    def read_u32(self, field: str) -> int:
        return int.from_bytes(self.take(4, field), "little", signed=False)

    def read_i16(self, field: str) -> int:
        return int.from_bytes(self.take(2, field), "little", signed=True)

    def read_pascal_cp1252(self, field: str) -> str:
        size = self.read_u8(f"{field}.length")
        return decode_compact_acp(self.take(size, field))


# =============================================================================
# Electrical Type Glyph Constants
# =============================================================================
# Arrow dimensions in mils (1 mil = 1 SVG pixel at standard scale)
ARROW_LENGTH = 6  # Distance from arrow tip to base
ARROW_HALF_HEIGHT = 2  # Half-height of arrow (+/-2 from center)
BIDIR_GAP = 1  # Gap between bidirectional arrows
BIDIR_TOTAL_LENGTH = 13  # Total length of bidirectional symbol

# Symbol fill color (surface/background color from Altium)
SYMBOL_FILL_COLOR = "#F8FCFF"


# =============================================================================
# IEEE Symbol Constants
# =============================================================================
# All dimensions are in mils (1 mil = 1 SVG pixel at standard scale).
# The offsets below position each symbol family relative to the pin body end.

# Inner symbol base offset from body_end (toward inside of symbol)
INNER_SYMBOL_OFFSET = 4  # Distance from body_end into symbol body

# Inner edge symbol - at the body edge (no offset)
INNER_EDGE_OFFSET = 0

# Outer edge symbol offset from hot_spot
OUTER_EDGE_DOT_OFFSET = 3  # Dot radius

# Schmitt trigger dimensions (larger symbol)
SCHMITT_WIDTH = 16
SCHMITT_HEIGHT = 8

# Pulse symbol dimensions
PULSE_STEP_WIDTH = 4
PULSE_HEIGHT = 4

# Internal pull resistor dimensions
PULL_RESISTOR_WIDTH = 6
PULL_RESISTOR_HEIGHT = 10

# Symbol line stroke (hairline with non-scaling)
SYMBOL_STROKE_WIDTH = 0.5

# =============================================================================
# Inner Symbol Text Offset Widths
# =============================================================================
# When an inner symbol is present, the pin name text must be pushed further
# into the component body to make room for the symbol. These widths are the
# additional offset applied to the margin.
#
# Representative widths:
#   - SCHMITT: extends 16 mils from body_end (cx-14 to cx+2)
#   - PULSE: extends 12 mils from body_end (cx-10 to cx+2)
#   - INTERNAL_PULL_*: extends 6 mils from body_end
#   - Others (diamond, triangle shapes): ~4-8 mils
# IEEE Symbol text offsets (in mils)
# These push the pin NAME text further from the body edge.
# Values are tuned to the current SVG contract.
INNER_SYMBOL_TEXT_OFFSETS = {
    IeeeSymbol.SCHMITT: 16,
    IeeeSymbol.PULSE: 12,
    IeeeSymbol.INTERNAL_PULL_UP: 6,
    IeeeSymbol.INTERNAL_PULL_DOWN: 6,
    IeeeSymbol.SHIFT_LEFT: 6,
    IeeeSymbol.POSTPONED_OUTPUT: 4,
    IeeeSymbol.OPEN_COLLECTOR: 4,
    IeeeSymbol.OPEN_COLLECTOR_PULL_UP: 4,
    IeeeSymbol.OPEN_EMITTER: 4,
    IeeeSymbol.OPEN_EMITTER_PULL_UP: 4,
    IeeeSymbol.OPEN_CIRCUIT_OUTPUT: 4,
    IeeeSymbol.HIZ: 4,
    IeeeSymbol.HIGH_CURRENT: 4,
    # Note: DOT and CLOCK are NOT valid at symbol_inner per Altium UI
    # Note: ACTIVE_LOW_INPUT is at outer_edge, not inner
}

# Inner edge symbols (only CLOCK is valid here per Altium UI)
INNER_EDGE_TEXT_OFFSETS = {
    IeeeSymbol.DOT: 1,
    IeeeSymbol.CLOCK: 2,
}

# =============================================================================
# IEEE Symbol Y Offsets (for bounds expansion)
# =============================================================================
# When IEEE symbols extend beyond the default +/-3 pixel vertical bounds,
# the innerBounds rectangle expands and the vertical center shifts.
# This affects designator text Y positioning for horizontal pins (DEG_0, DEG_180).
#
# Default innerBounds: +/-300000 DXP (+/-3 pixels) from pin line
#
# These offsets are subtracted from the designator Y position.
INNER_SYMBOL_Y_OFFSETS = {
    IeeeSymbol.PULSE: 0.0,
}


# =============================================================================
# Pin Text Measurement & Rendering
# =============================================================================
#
# Pin text has TWO different font sizes for different purposes:
#
# 1. MEASUREMENT SIZE (for text width calculation):
#    - Uses the PT size directly (e.g., 10pt -> measure at 10px)
#    - TTF metrics provide 0.00% error vs GDI+ at any size
#    - This matches what Altium uses internally for positioning
#
# 2. RENDERING SIZE (for SVG font-size attribute):
#    - Uses font-specific conversion factors:
#      * Arial: pt * 0.8 (10pt -> 8px)
#      * Times New Roman: pt * 0.9 (10pt -> 9px)
#      * Default: pt * 8/9 (~0.889)
#    - Uses FLOAT values (not int-truncated) to avoid right-aligned text gaps
#
# =============================================================================
# =============================================================================
# These flags control how text position is adjusted after initial placement.
# Text-alignment flags for the designator positioning helpers.
TEXT_ALIGN_NONE = 0  # NoUpdateCp - no offset applied
TEXT_ALIGN_RIGHT = 2  # X -= text_width
TEXT_ALIGN_CENTER = 6  # X -= text_width / 2
TEXT_ALIGN_BOTTOM = 8  # Y += font_height

# Perpendicular offset in mils.
# Applied only when text is perpendicular to the pin.
DESIGNATOR_PERPENDICULAR_OFFSET = 2  # 200000 internal units = 2 mils


def calculate_designator_text_alignment(
    orientation: "Rotation90", is_perpendicular: bool
) -> int:
    """
    Calculate TextAlignment flags for pin designator placement.

    Truth table:
    | Orientation | Perpendicular | Bottom | Right | Notes |
    |-------------|---------------|--------|-------|-------|
    | DEG_0       | False         | Yes    | No    | Aligned with pin |
    | DEG_0       | True          | No     | No    | Perpendicular |
    | DEG_90      | False         | Yes    | Yes   | Aligned with pin |
    | DEG_90      | True          | Yes    | No    | Perpendicular |
    | DEG_180     | False         | Yes    | Yes   | Aligned with pin |
    | DEG_180     | True          | No     | No    | Perpendicular |
    | DEG_270     | False         | Yes    | Yes   | Aligned with pin |
    | DEG_270     | True          | No     | No    | Perpendicular |

    Args:
        orientation: Pin orientation (DEG_0, DEG_90, DEG_180, DEG_270)
        is_perpendicular: True if text rotation differs from pin alignment

    Returns:
        TextAlignment flags (combination of TEXT_ALIGN_BOTTOM and TEXT_ALIGN_RIGHT)
    """
    # Import here to avoid circular dependency
    from .altium_sch_enums import Rotation90

    # Determine if pin is vertical
    pin_is_vertical = orientation in (Rotation90.DEG_90, Rotation90.DEG_270)

    # First clause: Apply Bottom unless perpendicular AND (DEG_0 or DEG_270)
    # (!flag || (orient != eRotate0 && orient != eRotate270)) ? Bottom : NoUpdateCp
    if is_perpendicular and orientation in (Rotation90.DEG_0, Rotation90.DEG_270):
        alignment = TEXT_ALIGN_NONE
    else:
        alignment = TEXT_ALIGN_BOTTOM

    # Second clause: Apply Right based on complex conditions
    # ((flag && !vertical(orient)) ? NoUpdateCp
    #  : ((flag || (orient != eRotate0 && orient != eRotate90)) ? Right : NoUpdateCp))
    if is_perpendicular and not pin_is_vertical:
        # Perpendicular text on horizontal pin: NoUpdateCp (no Right)
        pass  # Right not added
    elif is_perpendicular or orientation not in (Rotation90.DEG_0, Rotation90.DEG_90):
        # Either perpendicular, OR not DEG_0/DEG_90 -> add Right
        alignment |= TEXT_ALIGN_RIGHT

    return alignment


def apply_text_alignment_offset(
    x: float, y: float, text_width: float, font_height: float, alignment: int
) -> tuple[float, float]:
    """
    Apply TextAlignment offset to text position.

    Args:
        x: Initial X position
        y: Initial Y position
        text_width: Measured text width (from MeasureString)
        font_height: Measured font height (from MeasureString)
        alignment: TextAlignment flags

    Returns:
        Adjusted (x, y) position tuple
    """
    x_offset = 0.0
    y_offset = 0.0

    # Horizontal alignment
    if (alignment & TEXT_ALIGN_CENTER) == TEXT_ALIGN_CENTER:
        x_offset = text_width / 2.0
    elif (alignment & TEXT_ALIGN_RIGHT) == TEXT_ALIGN_RIGHT:
        x_offset = text_width

    # Vertical alignment
    if (alignment & TEXT_ALIGN_BOTTOM) == TEXT_ALIGN_BOTTOM:
        y_offset = font_height

    return (x - x_offset, y + y_offset)


@dataclass
class PinTextSettings:
    """
    Custom text settings for pin name or designator.

    Stored in PinTextData stream when custom settings are used.

    Font resolution:
    - font_id: Resolved numeric ID (from parsing or after FontIDManager resolution)
    - font_name/font_size: Unresolved font spec (from constructor, resolved at build time)

    At save time, if font_id is None but font_name is set, the owning schematic
    library resolves the font spec to a numeric ID via
    FontIDManager.get_or_create_font().

    Note: font_id and position_margin default to None to avoid serializing
    default values. When None, the system default is used (font_id=1, margin=0).
    """

    font_mode: PinItemMode = PinItemMode.DEFAULT
    font_id: int | None = (
        None  # Resolved font table index (1-based), None = use default (1)
    )
    font_name: str | None = (
        None  # Unresolved font name (e.g., "Arial"), resolved at build time
    )
    font_size: int | None = (
        None  # Unresolved font size in points, resolved at build time
    )
    font_bold: bool = False  # Font bold flag for resolution
    font_italic: bool = False  # Font italic flag for resolution
    color: int = 0x000000  # Win32 BGR format
    position_mode: PinItemMode = PinItemMode.DEFAULT
    position_margin: int | None = (
        None  # Internal units (100000 = 1 mil), None = use default (0)
    )
    position_margin_frac: int | None = (
        None  # Fractional sub-10000 precision, None = not present
    )
    position_vertical_margin: int | None = None
    position_vertical_margin_frac: int | None = None
    rotation: Rotation90 = Rotation90.DEG_0
    rotation_anchor: PinTextAnchor = PinTextAnchor.PIN


@dataclass(frozen=True)
class _PinTextRenderSpec:
    text: str
    display_text: str
    clean_text: str
    font_family: str
    font_size_px: float
    font_size: float
    line_height: float
    is_bold: bool
    is_italic: bool
    font_weight: str | None
    font_style: str | None
    fill: str
    text_width: float
    margin: float
    rotated: bool
    settings: PinTextSettings | None


def _managed_pin_text_width(
    ctx: _PaintSourceContext,
    text: str,
    *,
    font_id: int,
    font_name: str,
    font_size_px: float,
    bold: bool,
    italic: bool,
) -> float:
    width, _ = _managed_pin_text_bounds(
        ctx,
        text,
        font_id=font_id,
        font_name=font_name,
        font_size_px=font_size_px,
        bold=bold,
        italic=italic,
    )
    return width


def _pin_system_font_id(ctx: _PaintSourceContext) -> int:
    return ctx._painter_system_font_id()


def _managed_pin_text_bounds(
    ctx: _PaintSourceContext,
    text: str,
    *,
    font_id: int,
    font_name: str,
    font_size_px: float,
    bold: bool,
    italic: bool,
) -> tuple[float, float]:
    source_size = 10.0
    if ctx.font_manager is not None:
        font_spec = ctx.font_manager.get_font_info(font_id)
        if font_spec is not None:
            source_size = float(font_spec.get("size", source_size) or source_size)
    return _measure_managed_gdi_typographic_bounds(
        text,
        font_size_px,
        font_name,
        bold=bold,
        italic=italic,
        source_size=source_size,
        coordinate_scale=100_000,
    )


def _pin_text_width(
    ctx: _PaintSourceContext,
    text: str,
    *,
    font_id: int,
    font_name: str,
    font_size_px: float,
    bold: bool,
    italic: bool,
    use_altium_algorithm: bool = True,
) -> float:
    """Measure pin text through the selected legacy or Paint IR path."""
    if ctx._paint_ir_staging:
        return _managed_pin_text_width(
            ctx,
            text,
            font_id=font_id,
            font_name=font_name,
            font_size_px=font_size_px,
            bold=bold,
            italic=italic,
        )
    return measure_text_width(
        text,
        font_size_px,
        font_name,
        bold=bold,
        italic=italic,
        use_altium_algorithm=use_altium_algorithm,
    )


def _pin_text_settings_state(
    settings: PinTextSettings, margin_mils: float | None
) -> tuple[object, ...]:
    return (
        settings.font_mode,
        settings.font_id,
        settings.color,
        settings.position_mode,
        settings.position_margin,
        settings.position_margin_frac,
        settings.position_vertical_margin,
        settings.position_vertical_margin_frac,
        settings.rotation,
        settings.rotation_anchor,
        margin_mils,
    )


def _validate_pin_text_rotation(rotation: PinTextRotation | int | None) -> int | None:
    """
    Validate and normalize pin text rotation value.

    Args:
        rotation: Rotation value (PinTextRotation enum, int 0/90, or None)

    Returns:
        Normalized rotation (0, 90, or None)

    Raises:
        ValueError: If rotation is not 0, 90, or None
    """
    if rotation is None:
        return None
    if isinstance(rotation, PinTextRotation):
        return rotation.value
    if rotation in (0, 90):
        return rotation
    raise ValueError(f"Pin text rotation must be 0 or 90 degrees, got {rotation}")


def _resolve_pin_location_state(
    *,
    designator: str | None,
    name: str | None,
    x: int | None,
    y: int | None,
    orientation: int | PinOrientation,
    length: int,
) -> tuple[bool, CoordPoint, int, Rotation90]:
    is_user_mode = designator is not None and name is not None
    if is_user_mode and x is not None and y is not None:
        return (
            is_user_mode,
            CoordPoint(x // 10, y // 10),
            length // 10,
            Rotation90(int(orientation) & 0x03),
        )
    return is_user_mode, CoordPoint(), 30, Rotation90.DEG_0


def _resolve_pin_electrical_type(
    electrical_type: int | PinElectrical,
    *,
    is_user_mode: bool,
) -> PinElectrical:
    if not is_user_mode:
        return PinElectrical.PASSIVE
    if isinstance(electrical_type, PinElectrical):
        return electrical_type
    return PinElectrical(electrical_type)


def _resolve_owner_part_id(owner_part_id: int | None, designator: str | None) -> int:
    if owner_part_id is not None:
        return owner_part_id
    if designator is not None:
        return 1
    return -1


def _apply_constructor_text_settings(
    settings: PinTextSettings,
    *,
    font_name: str | None,
    font_size: int | None,
    font_bold: bool,
    font_italic: bool,
    rotation: int | None,
    margin_mils: float | None,
    color: int | None,
    reference_to_component: bool,
) -> float | None:
    has_font = any(
        (font_name is not None, font_size is not None, font_bold, font_italic)
    )
    has_position = (
        margin_mils is not None
        or (rotation is not None and rotation != 0)
        or reference_to_component
    )
    if has_font:
        settings.font_mode = PinItemMode.CUSTOM
        settings.font_name = font_name
        settings.font_size = font_size
        settings.font_bold = font_bold
        settings.font_italic = font_italic
    if color is not None:
        settings.color = color
        if not has_font:
            settings.font_mode = PinItemMode.CUSTOM
    if has_position:
        settings.position_mode = PinItemMode.CUSTOM
        if rotation is not None:
            settings.rotation = (
                Rotation90(rotation // 90) if rotation else Rotation90.DEG_0
            )
        if reference_to_component:
            settings.rotation_anchor = PinTextAnchor.COMPONENT
    return margin_mils


def _parse_pin_visibility_flags(
    view: _FoldedRecordView, pin_conglomerate: int
) -> tuple[bool, bool, bool, bool]:
    def _flag(field_name: str, bit_mask: int) -> bool:
        if view.has(field_name):
            return parse_bool(view.get(field_name))
        return (pin_conglomerate & bit_mask) != 0

    return (
        _flag("IsHidden", 0x04),
        _flag("ShowName", 0x08),
        _flag("ShowDesignator", 0x10),
        _flag("IsNotAccessible", 0x20),
    )


def _parse_pin_symbol_fields(
    record: dict[str, Any],
) -> tuple[
    IeeeSymbol | int,
    IeeeSymbol | int,
    IeeeSymbol | int,
    IeeeSymbol | int,
    SymbolLineWidth,
]:
    symbol_line_width = SymbolLineWidth.ZERO
    symbol_lw = record.get("SymBol_LineWidth", 0)
    if symbol_lw is not None:
        symbol_line_width = saved_byte_enum(
            SymbolLineWidth,
            int(symbol_lw),
            "SymBol_LineWidth",
            SymbolLineWidth.SMALL,
        )
    return (
        _byte_enum_or_raw_int(
            IeeeSymbol, int(record.get("SymBol_Inner", 0)), "SymBol_Inner"
        ),
        _byte_enum_or_raw_int(
            IeeeSymbol, int(record.get("SymBol_Outer", 0)), "SymBol_Outer"
        ),
        _byte_enum_or_raw_int(
            IeeeSymbol, int(record.get("SymBol_InnerEdge", 0)), "SymBol_InnerEdge"
        ),
        _byte_enum_or_raw_int(
            IeeeSymbol, int(record.get("SymBol_OuterEdge", 0)), "SymBol_OuterEdge"
        ),
        symbol_line_width,
    )


def _translate_pin_font_id(
    font_manager: "FontIDManager | None", raw_font_id: int
) -> int:
    return font_manager.translate_in(raw_font_id) if font_manager else raw_font_id


def _apply_pin_text_position_conglomerate(
    settings: PinTextSettings,
    *,
    value: int | None,
) -> None:
    if value is None:
        return
    if value & 0x01:
        settings.position_mode = PinItemMode.CUSTOM
        settings.rotation_anchor = PinTextAnchor((value >> 1) & 0x01)
        settings.rotation = Rotation90((value >> 2) & 0x03)
    if value & 0x10:
        settings.font_mode = PinItemMode.CUSTOM


def _read_optional_pin_text_value(
    view: _FoldedRecordView,
    *field_names: str,
) -> Any:
    for field_name in field_names:
        if view.has(field_name):
            value = view.get(field_name)
            if isinstance(value, str):
                try:
                    return int(value)
                except ValueError:
                    return value
            return value
    return None


def _parse_pin_text_settings_from_record(
    view: _FoldedRecordView,
    *,
    settings: PinTextSettings,
    prefix: str,
    font_manager: "FontIDManager | None",
) -> None:
    legacy_prefix = f"{prefix}_"
    _apply_pin_text_position_conglomerate(
        settings,
        value=_read_optional_pin_text_value(view, f"Pin{prefix}_PositionConglomerate"),
    )

    font_mode = _read_optional_pin_text_value(view, f"{prefix}FontMode")
    if font_mode is not None:
        settings.font_mode = PinItemMode(int(font_mode))
    position_mode = _read_optional_pin_text_value(view, f"{prefix}PositionMode")
    if position_mode is not None:
        settings.position_mode = PinItemMode(int(position_mode))
    rotation_relative = _read_optional_pin_text_value(
        view, f"{prefix}CustomRotationRelative"
    )
    if rotation_relative is not None:
        settings.rotation = Rotation90(int(rotation_relative))
    rotation_anchor = _read_optional_pin_text_value(
        view, f"{prefix}CustomRotationAnchor"
    )
    if rotation_anchor is not None:
        settings.rotation_anchor = PinTextAnchor(int(rotation_anchor))

    position_margin = _read_optional_pin_text_value(
        view,
        f"{legacy_prefix}CustomPosition_Margin",
        f"{prefix}CustomPositionMargin",
    )
    if position_margin is not None:
        settings.position_margin = int(position_margin)
    position_margin_frac = _read_optional_pin_text_value(
        view,
        f"{legacy_prefix}CustomPosition_Margin_Frac",
        f"{prefix}CustomPositionMarginFrac",
    )
    if position_margin_frac is not None:
        settings.position_margin_frac = int(position_margin_frac)
    vertical_margin = _read_optional_pin_text_value(
        view, f"{prefix}_CustomPosition_VerticalMargin"
    )
    if vertical_margin is not None:
        settings.position_vertical_margin = int(vertical_margin)
    vertical_margin_frac = _read_optional_pin_text_value(
        view, f"{prefix}_CustomPosition_VerticalMargin_Frac"
    )
    if vertical_margin_frac is not None:
        settings.position_vertical_margin_frac = int(vertical_margin_frac)
    font_id = _read_optional_pin_text_value(
        view,
        f"{legacy_prefix}CustomFontID",
        f"{prefix}CustomFontID",
    )
    if font_id is not None:
        settings.font_id = _translate_pin_font_id(font_manager, int(font_id))
    color = _read_optional_pin_text_value(
        view,
        f"{legacy_prefix}CustomColor",
        f"{prefix}CustomColor",
    )
    if color is not None:
        settings.color = int(color)


def _cache_pin_text_margin(
    settings: PinTextSettings,
) -> tuple[float | None, float | None]:
    if settings.position_margin is None:
        return None, None
    margin_frac = settings.position_margin_frac or 0
    return (
        settings.position_margin + margin_frac / 100000.0,
        settings.position_margin * 10 + margin_frac / 10000.0,
    )


def _write_pin_text_settings(
    record: dict[str, object],
    *,
    prefix: str,
    settings: PinTextSettings,
    margin_mils: float | None,
    font_manager: "FontIDManager | None" = None,
) -> None:
    conglomerate = _write_pin_position_settings(
        record, prefix=prefix, settings=settings, margin_mils=margin_mils
    )
    conglomerate |= _write_pin_font_settings(
        record, prefix=prefix, settings=settings, font_manager=font_manager
    )
    if conglomerate != 0:
        record[f"Pin{prefix}_PositionConglomerate"] = str(conglomerate)


def _write_pin_position_settings(
    record: dict[str, object],
    *,
    prefix: str,
    settings: PinTextSettings,
    margin_mils: float | None,
) -> int:
    if settings.position_mode != PinItemMode.CUSTOM:
        return 0
    conglomerate = (
        0x01 | settings.rotation_anchor.value << 1 | settings.rotation.value << 2
    )
    if margin_mils is not None:
        internal_coord = int(round(margin_mils * 10000))
        margin_whole, margin_frac = _split_coord_truncating_toward_zero(internal_coord)
        if margin_whole != 0 or settings.position_margin is not None:
            record[f"{prefix}_CustomPosition_Margin"] = str(margin_whole)
        if margin_frac != 0:
            record[f"{prefix}_CustomPosition_Margin_Frac"] = str(margin_frac)
    vertical_whole = settings.position_vertical_margin or 0
    vertical_frac = settings.position_vertical_margin_frac or 0
    if vertical_whole != 0:
        record[f"{prefix}_CustomPosition_VerticalMargin"] = str(vertical_whole)
    if vertical_frac != 0:
        record[f"{prefix}_CustomPosition_VerticalMargin_Frac"] = str(vertical_frac)
    return conglomerate


def _write_pin_font_settings(
    record: dict[str, object],
    *,
    prefix: str,
    settings: PinTextSettings,
    font_manager: "FontIDManager | None",
) -> int:
    if settings.font_mode != PinItemMode.CUSTOM:
        return 0
    output_font_id = (
        font_manager.translate_out(settings.font_id)
        if font_manager is not None and settings.font_id is not None
        else settings.font_id
    )
    if output_font_id not in (None, 0):
        record[f"{prefix}_CustomFontID"] = str(
            _checked_i16(int(output_font_id), f"{prefix}_CustomFontID")
        )
    if settings.color != 0:
        record[f"{prefix}_CustomColor"] = str(
            _checked_unsigned(settings.color, 0x7FFF_FFFF, f"{prefix}_CustomColor")
        )
    return 0x10


class AltiumSchPin(SchPrimitive):
    """
    PIN record.

    Represents a component pin with electrical properties, position,
    and optional IEEE symbol decorations.

    This class supports two construction modes:

    1. **User-friendly constructor**:
       Pass designator, name, position, and optional styling parameters.
       pin = AltiumSchPin("1", "VCC", 0, 0)
       pin = AltiumSchPin("1", "VCC", 0, 0, name_font="Arial", name_margin_mils=150)

    2. **Parsing mode** (internal):
       Call with no arguments, then populate via parse_from_record() or binary parsing.
       pin = AltiumSchPin()
       pin.parse_from_record(record_dict)

    When any styling parameter is provided (name_font, name_color, margin, etc.),
    a PinTextData stream will be generated in the SchLib file to store these settings.

    See Also:
        make_sch_pin(): Public high-level factory using SchPointMils, SchFontSpec,
            and ColorValue boundary types.
        AltiumSchLib.add_symbol(): Canonical container-owned symbol authoring path.
    """

    def __init__(
        self,
        designator: str | None = None,
        name: str | None = None,
        x: int | None = None,
        y: int | None = None,
        *,  # All remaining args are keyword-only
        orientation: int | PinOrientation = 0,
        length: int = 300,
        electrical_type: int | PinElectrical = PinElectrical.INPUT,
        pin_color: int = 0x000000,
        hidden: bool = False,
        name_visible: bool = True,
        designator_visible: bool = True,
        owner_part_id: int | None = None,
        owner_part_display_mode: int = 0,
        # Custom font/style settings - None means no customization
        name_font: str | None = None,
        name_font_size: int | None = None,
        name_font_bold: bool = False,
        name_font_italic: bool = False,
        name_rotation: PinTextRotation | int | None = None,
        name_margin_mils: float | None = None,
        name_color: int | None = None,
        name_reference_to_component: bool = False,
        designator_font: str | None = None,
        designator_font_size: int | None = None,
        designator_font_bold: bool = False,
        designator_font_italic: bool = False,
        designator_rotation: PinTextRotation | int | None = None,
        designator_margin_mils: float | None = None,
        designator_color: int | None = None,
        designator_reference_to_component: bool = False,
        # Advanced settings
        description: str = "",
        swap_id_pin: str = "",
        swap_id_part: str = "",
        swap_id_sequence: str = "",
        default_value: str = "",
        defined_functions: Sequence[str] | None = None,
        selected_functions: Sequence[str] | None = None,
        # IEEE symbols
        symbol_inner: IeeeSymbol | int = IeeeSymbol.NONE,
        symbol_outer: IeeeSymbol | int = IeeeSymbol.NONE,
        symbol_inner_edge: IeeeSymbol | int = IeeeSymbol.NONE,
        symbol_outer_edge: IeeeSymbol | int = IeeeSymbol.NONE,
    ) -> None:
        """
        Create a new AltiumSchPin.

        This is the record-level constructor. Public authoring examples should
        prefer make_sch_pin(...) so coordinates, fonts, and colors use the
        higher-level helper types.

        When called with no arguments, creates a blank pin for parsing mode.

        Args:
            designator: Pin number/designator shown on schematic (e.g., "1", "A1", "VCC").
                This is the electrical identifier used in netlists.
            name: Pin name describing function (e.g., "VCC", "DATA0", "CLK").
                Shown adjacent to pin unless name_visible=False.
            x: X position in mils (1 mil = 0.001 inch = 0.0254 mm).
            y: Y position in mils. Pins are typically spaced 100 mils apart.
            orientation: Pin orientation (0=Right, 1=Up, 2=Left, 3=Down).
            length: Pin length in mils (default 300).
            electrical_type: Electrical type (PinElectrical enum or int 0-7).
            pin_color: Pin line color in Win32 BGR format (0x00BBGGRR).
            hidden: Hide entire pin on schematic.
            name_visible: Show pin name text.
            designator_visible: Show pin designator text.
            owner_part_id: Part ID for multi-part symbols (default 1).
            owner_part_display_mode: Display mode variant.
            name_font: Font family for name text. None = no customization.
            name_font_size: Font size for name text. None = no customization.
            name_rotation: Name text rotation (0 or 90 degrees, or PinTextRotation enum).
            name_margin_mils: Name margin/offset in mils from default position.
            name_color: Name text color in Win32 BGR format.
            name_reference_to_component: Name position relative to component (not pin).
            designator_font: Font family for designator text.
            designator_font_size: Font size for designator text.
            designator_rotation: Designator text rotation (0 or 90 degrees).
            designator_margin_mils: Designator margin/offset in mils.
            designator_color: Designator text color in Win32 BGR format.
            designator_reference_to_component: Designator position relative to component.
            description: Pin description (for documentation).
            swap_id_pin: Pin swap group identifier.
            swap_id_part: Swap ID part identifier.
            swap_id_sequence: Swap ID sequence.
            default_value: Default logic value for simulation.
            symbol_inner: IEEE symbol inside component body.
            symbol_outer: IEEE symbol outside component body.
            symbol_inner_edge: IEEE symbol at inner edge (e.g., clock).
            symbol_outer_edge: IEEE symbol at outer edge (e.g., negation dot).

        Raises:
            ValueError: If name_rotation or designator_rotation is not 0 or 90.

            Create a pin with custom font styling:

            Create a pin with custom text positioning:

            Create a clock input with IEEE symbol:
        """
        super().__init__()

        # Validate rotation values early
        name_rotation = _validate_pin_text_rotation(name_rotation)
        designator_rotation = _validate_pin_text_rotation(designator_rotation)

        is_user_mode, self.location, self._length, self.orientation = (
            _resolve_pin_location_state(
                designator=designator,
                name=name,
                x=x,
                y=y,
                orientation=orientation,
                length=length,
            )
        )

        # Fractional coordinate precision (legacy Altium text format)
        # These fields store sub-10000 precision for coordinates/lengths
        # When None, the field is not written to output (not present in original)
        self.location_x_frac: int | None = None
        self.location_y_frac: int | None = None
        self.pin_length_frac: int | None = None

        # Computed length in mils (combines length + pin_length_frac)
        # Set at parse time, used by length_mils property
        # Compute _length_mils once at parse time.
        self._length_mils: float = self._length * 10.0

        # Identification
        self.designator = str(designator) if designator is not None else "0"
        self.name = str(name) if name is not None else "0"
        self.description = description
        self._has_designator = False
        self._has_name = False
        self._has_description = False
        self._used_utf8_designator = False
        self._used_utf8_name = False
        self._used_utf8_description = False

        # Electrical properties
        self.electrical = _resolve_pin_electrical_type(
            electrical_type,
            is_user_mode=is_user_mode,
        )
        self.formal_type: StdLogicState | int = StdLogicState.FORCING_UNKNOWN
        self.default_value = default_value

        # Visibility flags
        self.is_hidden = hidden
        self.show_name = name_visible
        self.show_designator = designator_visible
        self.is_not_accessible: bool = False

        # Appearance
        self.color = pin_color
        self.symbol_line_width: SymbolLineWidth = SymbolLineWidth.ZERO

        # IEEE symbol decorations
        self.symbol_inner = (
            IeeeSymbol(symbol_inner) if isinstance(symbol_inner, int) else symbol_inner
        )
        self.symbol_outer = (
            IeeeSymbol(symbol_outer) if isinstance(symbol_outer, int) else symbol_outer
        )
        self.symbol_inner_edge = (
            IeeeSymbol(symbol_inner_edge)
            if isinstance(symbol_inner_edge, int)
            else symbol_inner_edge
        )
        self.symbol_outer_edge = (
            IeeeSymbol(symbol_outer_edge)
            if isinstance(symbol_outer_edge, int)
            else symbol_outer_edge
        )

        # Pin swapping
        self.swap_id_pin = swap_id_pin
        self.swap_id_pair: str = ""
        if swap_id_sequence:
            self.swap_id_part_and_pin = f"{swap_id_part}|&|{swap_id_sequence}"
        else:
            self.swap_id_part_and_pin = swap_id_part if swap_id_part else "|&|"
        self._has_swap_id_part: bool = (
            False  # Track if SwapIDPart was present in original
        )
        self._used_utf8_swap_id_part: bool = False
        self._has_default_value: bool = False
        self._used_utf8_default_value: bool = False

        # Advanced properties
        self.pin_package_length: int = 0
        self.propagation_delay: float = 0.0
        self.hidden_net_name: str = ""

        # Owner tracking
        self.owner_index_additional_list: bool = False
        self.owner_part_id: int | None = _resolve_owner_part_id(
            owner_part_id, designator
        )
        # False only for a parsed ASCII pin that stores no OwnerPartId field.
        self._owner_part_id_stored = True
        self.owner_part_display_mode = owner_part_display_mode

        # Text customization (used by PinTextData stream)
        # Store all styling directly in settings, not in duplicate private attrs.
        self.name_settings = PinTextSettings()
        self.designator_settings = PinTextSettings()

        # Multi-function pin support (Altium accepts arbitrary strings without
        # rejecting characters; guard only against bare str/bytes iteration).
        if defined_functions:
            if isinstance(defined_functions, (str, bytes)):
                raise TypeError("defined_functions must be a sequence of strings")
            self.defined_functions: list[str] = [str(v) for v in defined_functions]
        else:
            self.defined_functions = []
        if selected_functions:
            if isinstance(selected_functions, (str, bytes)):
                raise TypeError("selected_functions must be a sequence of strings")
            self.selected_functions: list[str] = [str(v) for v in selected_functions]
        else:
            self.selected_functions = []
        self.hide_name_as_function: bool = False
        self.symbolic_name: str = ""
        self.show_symbolic_name_as_function: bool = False

        # Connection tracking (SchDoc only)
        self.connected_object_id: str = ""

        # Raw binary data
        self._raw_binary: bytes | None = None
        self._source_pascal_bytes: dict[str, bytes] = {}
        # Pin attribute -> value read from a stored PinWideText entry.
        self._wide_text_read: dict[str, str] = {}
        self._font_manager: "FontIDManager | None" = None

        # === Custom styling ===
        # Store all styling in PinTextSettings - no private attrs for font/color/rotation

        # Computed margin values in mils (used by SVG renderer, serialization)
        # These remain as private attrs since they're computed values, not font specs
        self._name_margin_mils: float | None = name_margin_mils
        self._designator_margin_mils: float | None = designator_margin_mils

        self._name_margin_mils = _apply_constructor_text_settings(
            self.name_settings,
            font_name=name_font,
            font_size=name_font_size,
            font_bold=name_font_bold,
            font_italic=name_font_italic,
            rotation=name_rotation,
            margin_mils=name_margin_mils,
            color=name_color,
            reference_to_component=name_reference_to_component,
        )
        self._designator_margin_mils = _apply_constructor_text_settings(
            self.designator_settings,
            font_name=designator_font,
            font_size=designator_font_size,
            font_bold=designator_font_bold,
            font_italic=designator_font_italic,
            rotation=designator_rotation,
            margin_mils=designator_margin_mils,
            color=designator_color,
            reference_to_component=designator_reference_to_component,
        )

        # The legacy _needs_pintextdata and _use_custom_fonts flags were removed.
        # Use the needs_pintextdata property instead, which computes the same value
        self._capture_pin_text_source_state()

    def _capture_pin_text_source_state(self) -> None:
        self._source_formal_type = self.formal_type
        self._source_electrical = self.electrical
        self._source_orientation = self.orientation
        self._source_is_hidden = self.is_hidden
        self._source_show_name = self.show_name
        self._source_show_designator = self.show_designator
        self._source_is_not_accessible = self.is_not_accessible
        self._source_owner_index_additional_list = self.owner_index_additional_list
        self._source_length_mils = self._length_mils
        self._source_location = CoordPoint(
            self.location.x,
            self.location.y,
            self.location.x_frac,
            self.location.y_frac,
        )
        self._source_color = self.color
        self._source_symbol_inner_edge = self.symbol_inner_edge
        self._source_symbol_outer_edge = self.symbol_outer_edge
        self._source_symbol_inner = self.symbol_inner
        self._source_symbol_outer = self.symbol_outer
        self._source_symbol_line_width = self.symbol_line_width
        self._source_name = self.name
        self._source_designator = self.designator
        self._source_description = self.description
        self._source_swap_id_pin = self.swap_id_pin
        self._source_swap_id_pair = self.swap_id_pair
        self._source_swap_id_part_and_pin = self.swap_id_part_and_pin
        self._source_default_value = self.default_value
        self._source_pin_package_length = self.pin_package_length
        self._source_propagation_delay = self.propagation_delay
        self._source_pin_conglomerate = self._text_pin_conglomerate()
        self._source_name_settings_state = _pin_text_settings_state(
            self.name_settings, self._name_margin_mils
        )
        self._source_designator_settings_state = _pin_text_settings_state(
            self.designator_settings, self._designator_margin_mils
        )
        self._source_defined_functions = list(self.defined_functions)
        self._source_selected_functions = list(self.selected_functions)
        self._source_hide_name_as_function = self.hide_name_as_function
        self._source_symbolic_name = self.symbolic_name
        self._source_show_symbolic_name_as_function = (
            self.show_symbolic_name_as_function
        )

    @property
    def record_type(self) -> SchRecordType:
        return SchRecordType.PIN

    @property
    def x_mils(self) -> float:
        """
        X position in mils.
        """
        return self.location.x * 10.0 + self.location.x_frac / 10000.0

    @property
    def y_mils(self) -> float:
        """
        Y position in mils.
        """
        return self.location.y * 10.0 + self.location.y_frac / 10000.0

    @property
    def length_mils(self) -> float:
        """
        Pin length in mils.

                Value is computed once at parse time from the whole and fractional
                pin-length fields.
        """
        return self._length_mils

    @property
    def length(self) -> int:
        """
        Pin length in 10-mil units (internal Altium units).

                Setting this property also updates _length_mils to keep them in sync.
        """
        return self._length

    @length.setter
    def length(self, value: int) -> None:
        """
        Set pin length and sync _length_mils.

                The _length_mils value will be set to value * 10.0 (whole mils only).
                If fractional precision is needed, _length_mils can be set directly after.
        """
        self._length = value
        self._length_mils = value * 10.0

    @property
    def name_margin_mils(self) -> float | None:
        """
        Name margin in mils, or None if using default.

                Value is computed once at parse time from position_margin + position_margin_frac.
                For SchLib pins, set from PinTextData stream.
                For SchDoc pins, set from Name_CustomPosition_Margin fields.
        """
        return self._name_margin_mils

    @property
    def designator_margin_mils(self) -> float | None:
        """
        Designator margin in mils, or None if using default.

                Value is computed once at parse time from position_margin + position_margin_frac.
                For SchLib pins, set from PinTextData stream.
                For SchDoc pins, set from Designator_CustomPosition_Margin fields.
        """
        return self._designator_margin_mils

    @property
    def needs_custom_name_pintextdata(self) -> bool:
        """
        Check if name needs custom PinTextData entry.

                This is the canonical detection path for name-side PinTextData.
        """
        return (
            self.name_settings.font_mode == PinItemMode.CUSTOM
            or self.name_settings.position_mode == PinItemMode.CUSTOM
        )

    @property
    def needs_custom_designator_pintextdata(self) -> bool:
        """
        Check if designator needs custom PinTextData entry.

                This is the canonical detection path for designator-side PinTextData.
        """
        return (
            self.designator_settings.font_mode == PinItemMode.CUSTOM
            or self.designator_settings.position_mode == PinItemMode.CUSTOM
        )

    @property
    def needs_pintextdata(self) -> bool:
        """
        Check if this pin needs any PinTextData entry (name or designator).

                This is the canonical detection path for whether any PinTextData is
                needed for the pin.
        """
        return (
            self.needs_custom_name_pintextdata
            or self.needs_custom_designator_pintextdata
        )

    @property
    def electrical_name(self) -> str:
        """
        Human-readable electrical type name.
        """
        return PIN_ELECTRICAL_NAMES.get(self.electrical, f"Unknown({self.electrical})")

    @property
    def orientation_name(self) -> str:
        """
        Human-readable orientation name.
        """
        return ROTATION_NAMES.get(self.orientation, f"Unknown({self.orientation})")

    def parse_from_record(
        self,
        record: dict[str, Any],
        font_manager: "FontIDManager | None" = None,
    ) -> None:
        """
        Parse PIN from record dictionary.

        PIN records can be binary (__BINARY_DATA__) or text-based.
        Most PIN records in SchLib files are binary.

        Args:
           record: Source record dictionary
            font_manager: Optional FontIDManager for font ID translation
        """
        super().parse_from_record(record)
        self._font_manager = font_manager

        # Check if this is a binary record
        if "__BINARY_DATA__" in record:
            self._source_is_binary = True
            self._parse_binary(record["__BINARY_DATA__"])
        else:
            self._source_is_binary = False
            self._parse_text(record)

    def _parse_text(self, record: dict[str, Any]) -> None:
        """
        Parse PIN from text record (rare, but possible in some files).

                Note: Altium files may have UPPERCASE keys (older exports) or MixedCase
                keys (newer exports). All lookups use case-insensitive helpers.
        """
        # The parse below never mutates the record, so one shared casefolded
        # view serves validation and every optional-field read.
        view = _FoldedRecordView(record)
        _validate_pin_text_numeric_fields(view)

        # Location - use case-insensitive lookup for LOCATION.X vs Location.X
        self.location = CoordPoint(
            view.get_int("Location.X", 0),
            view.get_int("Location.Y", 0),
        )

        # Fractional precision (legacy Altium format, sub-10000 precision)
        # Only set if present in original record (use None = not present)
        if view.has("Location.X_Frac"):
            frac_val = view.get_int("Location.X_Frac", 0)
            self.location_x_frac = frac_val
            self.location.x_frac = frac_val
        if view.has("Location.Y_Frac"):
            frac_val = view.get_int("Location.Y_Frac", 0)
            self.location_y_frac = frac_val
            self.location.y_frac = frac_val
        if view.has("PinLength_Frac"):
            self.pin_length_frac = view.get_int("PinLength_Frac", 0)

        # Basic properties
        # Note: Altium omits Name/Designator fields when they're empty strings.
        # Default to empty string when parsing files, not '0' like the constructor.
        serializer = AltiumSerializer()
        self.designator, self._has_designator, self._used_utf8_designator = (
            read_dynamic_string_field(
                serializer,
                record,
                self._record,
                "Designator",
                default="",
            )
        )
        self.name, self._has_name, self._used_utf8_name = read_dynamic_string_field(
            serializer,
            record,
            self._record,
            "Name",
            default="",
        )
        self.description, self._has_description, self._used_utf8_description = (
            read_dynamic_string_field(
                serializer,
                record,
                self._record,
                "Description",
                default="",
            )
        )

        # Length - default to 0 because Altium omits PinLength field when length=0
        self.length = view.get_int("PinLength", 0)

        # Compute _length_mils at parse time from the whole and fractional fields.
        # Formula: length is in 10-mil units, pin_length_frac is in DXP units (1/10000 mil)
        # _length_mils = length * 10 + pin_length_frac / 10000.0
        frac = self.pin_length_frac or 0
        self._length_mils = self.length * 10 + frac / 10000.0

        # Orientation - can come from 'Orientation' field OR from PinConglomerate bits 0-1
        # In SchDoc text records, orientation is stored in PinConglomerate, not a separate field
        if view.has("Orientation"):
            self.orientation = Rotation90(view.get_int("Orientation") & 0x03)
        else:
            # Extract from PinConglomerate (bits 0-1)
            pin_conglomerate = view.get_int("PinConglomerate", 0)
            self.orientation = Rotation90(pin_conglomerate & 0x03)

        # Electrical type
        self.electrical = _import_pin_electrical(view.get_int("Electrical", 0))

        # FormalType native JSON field
        self.formal_type = _byte_enum_or_raw_int(
            StdLogicState, view.get_int("FormalType", 0), "FormalType"
        )

        pin_conglomerate = view.get_int("PinConglomerate", 0)
        (
            self.is_hidden,
            self.show_name,
            self.show_designator,
            self.is_not_accessible,
        ) = _parse_pin_visibility_flags(view, pin_conglomerate)
        # Altium's pin import intentionally clears the persisted conglomerate lock bit.
        self.graphically_locked = False

        # Color
        self.color = view.get_int("Color", 0)

        (
            self.symbol_inner,
            self.symbol_outer,
            self.symbol_inner_edge,
            self.symbol_outer_edge,
            self.symbol_line_width,
        ) = _parse_pin_symbol_fields(self._record)

        # Owner tracking
        if view.has("OwnerIndex"):
            self.owner_index = view.get_int("OwnerIndex")
        if view.has("OwnerIndexForSaveAdditionalList"):
            self.owner_index_additional_list = parse_bool(
                view.get("OwnerIndexForSaveAdditionalList")
            )

        # Swap IDs
        # SwapIdPin is for individual pin ID
        self.swap_id_pin = view.get_str("SwapIdPin", "")
        self.swap_id_pair = view.get_str("SwapIdPair", "")
        # SwapIDPart stores part/sequence mapping (e.g., "|&|" or "part|&|seq").
        # Native import reads this through MBCS processing, so escaped pipe
        # sentinels such as 0xA6 must become literal separators before binary
        # SchLib serialization.
        (
            self.swap_id_part_and_pin,
            self._has_swap_id_part,
            self._used_utf8_swap_id_part,
        ) = read_dynamic_string_field(
            serializer,
            record,
            self._record,
            "SwapIDPart",
            default="",
        )
        (
            self.default_value,
            self._has_default_value,
            self._used_utf8_default_value,
        ) = read_dynamic_string_field(
            serializer,
            record,
            self._record,
            "DefaultValue",
            default="",
        )
        self.pin_package_length = view.get_int(
            "PinPackageLength", 0
        ) * 100000 + view.get_int("PinPackageLength_Frac", 0)
        self.propagation_delay = _parse_pin_delay(view.get("PinPropagationDelay", 0.0))
        self.hide_name_as_function = parse_bool(
            view.get("HidePinNameAsFunction", False)
        )
        self.selected_functions = self._parse_alternate_pin_functions(
            view, "PinSelectedFunctionsCount", "PinSelectedFunction"
        )
        self.defined_functions = self._parse_alternate_pin_functions(
            view, "PinDefinedFunctionsCount", "PinDefinedFunction"
        )
        self.symbolic_name = view.get_str("PinSymbolicName", "")
        self.show_symbolic_name_as_function = parse_bool(
            view.get("ShowPinSymbolicNameAsFunction", False)
        )

        _parse_pin_text_settings_from_record(
            view,
            settings=self.name_settings,
            prefix="Name",
            font_manager=self._font_manager,
        )
        _parse_pin_text_settings_from_record(
            view,
            settings=self.designator_settings,
            prefix="Designator",
            font_manager=self._font_manager,
        )

        # Compute margin values and position conglomerates when custom settings detected
        # The legacy _needs_pintextdata/_use_custom_fonts flags were removed.
        # Use the needs_pintextdata property instead
        name_has_custom = (
            self.name_settings.position_mode == PinItemMode.CUSTOM
            or self.name_settings.font_mode == PinItemMode.CUSTOM
        )
        des_has_custom = (
            self.designator_settings.position_mode == PinItemMode.CUSTOM
            or self.designator_settings.font_mode == PinItemMode.CUSTOM
        )
        if name_has_custom or des_has_custom:
            (
                self._name_custom_position_margin,
                self._name_margin_mils,
            ) = _cache_pin_text_margin(self.name_settings)
            (
                self._designator_custom_position_margin,
                self._designator_margin_mils,
            ) = _cache_pin_text_margin(self.designator_settings)
        self.owner_part_id = view.get_int("OwnerPartId", -1)
        self._owner_part_id_stored = view.has("OwnerPartId")
        self.owner_part_display_mode = view.get_int("OwnerPartDisplayMode", 0)
        self._capture_primitive_source_state()
        self._capture_pin_text_source_state()
        self._raw_pin_conglomerate = view.get_int("PinConglomerate", 0)

    @staticmethod
    def _parse_alternate_pin_functions(
        view: _FoldedRecordView, count_field: str, item_prefix: str
    ) -> list[str]:
        # Altium's alternate pin functions import reads the count with Altium's
        # ASCII-only integer import (the ASCII-only integer read, then the integer
        # read's int.TryParse: 0 for text that is not an Int32) and adds one function
        # per count, so a count of 0 or less adds none.
        count = view.get_int(count_field, 0)
        if not 0 < count <= _INT32_MAX:
            return []
        return [
            view.get_str(f"{item_prefix}{index}", "") for index in range(1, count + 1)
        ]

    def _read_binary_pascal(self, cursor: "_BinaryPinCursor", field: str) -> str:
        start = cursor.offset
        value = cursor.read_pascal_cp1252(field)
        self._source_pascal_bytes[field] = cursor.data[start : cursor.offset]
        return value

    def _append_binary_pascal(
        self, data: bytearray, value: str, source: str, field: str
    ) -> None:
        """
        Write one binary pin string; an unchanged value keeps its stored bytes.

        A value read from PinWideText replaces the binary text on read
        (Altium's pins wide text update), so it can differ from
        the stored binary bytes while unchanged.
        """
        stored = self._source_pascal_bytes.get(field)
        if stored is not None and value == source:
            data.extend(stored)
            return
        _append_pascal_cp1252(data, value, field)

    def _parse_binary(self, binary_data: bytes) -> None:
        """
        Parse PIN from binary data.

        This is the primary parsing method for SchLib PIN records.
        Binary format based on native pin export format.
        """
        self._raw_binary = binary_data
        cursor = _BinaryPinCursor(binary_data)

        # Byte 0: RECORD instruction (single byte, should be 0x02)
        record_type = cursor.read_u8("RECORD")
        if record_type != SchRecordType.PIN:
            raise ValueError(f"Invalid PIN record type: {record_type}")
        # Bytes 1-4: OwnerIndex (int32 LE)
        self.owner_index = cursor.read_i32("OwnerIndex")

        # Bytes 5-6: OwnerPartId (int16 LE)
        self.owner_part_id = cursor.read_i16("OwnerPartId")

        # Byte 7: OwnerPartDisplayMode
        self.owner_part_display_mode = cursor.read_u8("OwnerPartDisplayMode")

        # Bytes 8-11: Symbol decorations (4 bytes)
        # Order from Altium: InnerEdge, OuterEdge, Inside, Outside
        self.symbol_inner_edge = _byte_enum_or_raw_int(
            IeeeSymbol, cursor.read_u8("SymbolInnerEdge"), "SymbolInnerEdge"
        )
        self.symbol_outer_edge = _byte_enum_or_raw_int(
            IeeeSymbol, cursor.read_u8("SymbolOuterEdge"), "SymbolOuterEdge"
        )
        self.symbol_inner = _byte_enum_or_raw_int(
            IeeeSymbol, cursor.read_u8("SymbolInner"), "SymbolInner"
        )
        self.symbol_outer = _byte_enum_or_raw_int(
            IeeeSymbol, cursor.read_u8("SymbolOuter"), "SymbolOuter"
        )

        # Description (Pascal string)
        self.description = self._read_binary_pascal(cursor, "Description")

        # FormalType (was incorrectly skipped as "unknown byte 0x01")
        self.formal_type = _byte_enum_or_raw_int(
            StdLogicState, cursor.read_u8("FormalType"), "FormalType"
        )

        # Electrical type byte
        self.electrical = _import_pin_electrical(cursor.read_u8("Electrical"))

        # PinConglomerate (orientation + visibility + flags)
        conglomerate = cursor.read_u8("PinConglomerate")
        self.orientation = Rotation90(conglomerate & 0x03)
        self.is_hidden = (conglomerate & 0x04) != 0
        self.show_name = (conglomerate & 0x08) != 0
        self.show_designator = (conglomerate & 0x10) != 0
        self.is_not_accessible = (conglomerate & 0x20) != 0
        self.graphically_locked = False
        self.owner_index_additional_list = (conglomerate & 0x80) != 0
        # Pin length (int16 LE, units of 10mil)
        self.length = cursor.read_i16("PinLength")

        # Compute the precombined length in mils at parse time.
        # Binary format has no frac field - length is stored as int16 in 10-mil units
        self._length_mils = self.length * 10.0

        # X, Y coordinates (int16 LE each, units of 10mil)
        x = cursor.read_i16("Location.X")
        y = cursor.read_i16("Location.Y")
        self.location = CoordPoint(x, y)

        # Color (Win32 format - int32 LE)
        self.color = cursor.read_u32("Color")

        # Name (Pascal string)
        # Use cp1252 (Windows-1252) as Altium is a Windows application
        self.name = self._read_binary_pascal(cursor, "Name")

        # Designator (Pascal string)
        self.designator = self._read_binary_pascal(cursor, "Designator")

        # SwapIdPin (Pascal string)
        self.swap_id_pin = self._read_binary_pascal(cursor, "SwapIdPin")

        # SwapIDPart (Pascal string) - format: "{part}|&|{sequence}"
        self.swap_id_part_and_pin = self._read_binary_pascal(cursor, "SwapIDPart")

        # DefaultValue (Pascal string)
        self.default_value = self._read_binary_pascal(cursor, "DefaultValue")

        # Store cursor position for potential extended data parsing
        self._parsed_cursor = cursor.offset
        self._source_formal_type = self.formal_type
        self._source_symbol_inner_edge = self.symbol_inner_edge
        self._source_symbol_outer_edge = self.symbol_outer_edge
        self._source_symbol_inner = self.symbol_inner
        self._source_symbol_outer = self.symbol_outer

    def serialize_to_record(self) -> dict[str, Any]:
        """
        Serialize PIN to record dictionary.

        Returns appropriate format based on source:
        - Binary format (SchLib): dictionary with __BINARY_DATA__
        - Text format (SchDoc): dictionary with key-value pairs
        """
        self._validate_authored_byte_enums()

        # Use text format if source was text (e.g., SchDoc files)
        if not getattr(self, "_source_is_binary", True):
            return self._serialize_text()

        # Default to binary format (SchLib)
        binary_data = self._serialize_binary()
        return {
            "RECORD": str(self.record_type.value),
            "__BINARY_RECORD__": True,
            "__BINARY_DATA__": binary_data,
        }

    def _validate_authored_byte_enums(self) -> None:
        for enum_type, value, source, field in (
            (StdLogicState, self.formal_type, self._source_formal_type, "FormalType"),
            (
                IeeeSymbol,
                self.symbol_inner_edge,
                self._source_symbol_inner_edge,
                "SymBol_InnerEdge",
            ),
            (
                IeeeSymbol,
                self.symbol_outer_edge,
                self._source_symbol_outer_edge,
                "SymBol_OuterEdge",
            ),
            (
                IeeeSymbol,
                self.symbol_inner,
                self._source_symbol_inner,
                "SymBol_Inner",
            ),
            (
                IeeeSymbol,
                self.symbol_outer,
                self._source_symbol_outer,
                "SymBol_Outer",
            ),
        ):
            if self._raw_record is not None and value == source:
                continue
            _named_byte_enum_value(enum_type, value, field)

    def _serialize_text(self) -> dict[str, Any]:
        """
        Serialize PIN to text-format record dictionary (for SchDoc files).

        Text format is used in SchDoc files where PINs are stored as
        key-value pairs rather than binary records.
        """
        self._validate_text_numeric_state()
        record: dict[str, object] = (
            dict(self._raw_record)
            if self._raw_record is not None
            else {"RECORD": str(self.record_type.value)}
        )
        self._serialize_managed_int(
            record,
            "OwnerIndex",
            ["OwnerIndex", "OWNERINDEX"],
            self.owner_index,
            self._source_owner_index,
        )
        self._serialize_text_header_fields(record)
        self._serialize_text_geometry_fields(record)
        self._serialize_text_identity_fields(record)
        self._serialize_text_symbol_fields(record)
        self._serialize_text_swap_and_metadata(record)
        self._serialize_text_visibility_fields(record)
        self._serialize_text_settings_fields(record)
        if self._raw_record is None:
            return self._order_fields_case_insensitively(
                record, self._authored_text_field_order()
            )
        return record

    def _authored_text_field_order(self) -> tuple[str, ...]:
        selected = tuple(
            f"PinSelectedFunction{index}"
            for index in range(1, len(self.selected_functions) + 1)
        )
        defined = tuple(
            f"PinDefinedFunction{index}"
            for index in range(1, len(self.defined_functions) + 1)
        )
        return (
            "RECORD",
            "OwnerIndex",
            "OwnerPartId",
            "OwnerPartDisplayMode",
            "SymBol_InnerEdge",
            "SymBol_OuterEdge",
            "SymBol_Inner",
            "SymBol_Outer",
            "Description",
            "FormalType",
            "Electrical",
            "PinConglomerate",
            "PinLength",
            "PinLength_Frac",
            "Location.X",
            "Location.X_Frac",
            "Location.Y",
            "Location.Y_Frac",
            "Color",
            "Name",
            "Designator",
            "SwapIdPin",
            "SwapIDPart",
            "DefaultValue",
            "SwapIdPair",
            "PinName_PositionConglomerate",
            "Name_CustomPosition_Margin",
            "Name_CustomPosition_Margin_Frac",
            "Name_CustomPosition_VerticalMargin",
            "Name_CustomPosition_VerticalMargin_Frac",
            "Name_CustomFontID",
            "Name_CustomColor",
            "PinDesignator_PositionConglomerate",
            "Designator_CustomPosition_Margin",
            "Designator_CustomPosition_Margin_Frac",
            "Designator_CustomPosition_VerticalMargin",
            "Designator_CustomPosition_VerticalMargin_Frac",
            "Designator_CustomFontID",
            "Designator_CustomColor",
            "SymBol_LineWidth",
            "PinPackageLength",
            "PinPackageLength_Frac",
            "PinPropagationDelay",
            "UniqueID",
            "HidePinNameAsFunction",
            "PinSelectedFunctionsCount",
            *selected,
            "PinDefinedFunctionsCount",
            *defined,
            "PinSymbolicName",
            "ShowPinSymbolicNameAsFunction",
            "IsSchematicBlockObject",
        )

    def _validate_text_numeric_state(self) -> None:
        _checked_i32(self.owner_index, "OwnerIndex")
        if self.owner_part_id is not None:
            _checked_i16(self.owner_part_id, "OwnerPartId")
        if self.owner_part_display_mode is not None:
            _checked_unsigned(
                self.owner_part_display_mode, 0xFF, "OwnerPartDisplayMode"
            )
        _checked_unsigned(self.color, 0xFFFF_FFFF, "Color")
        _checked_i16(self.location.x, "Location.X")
        _checked_i16(self.location.y, "Location.Y")
        _checked_i32(self.location.x_frac, "Location.X_Frac")
        _checked_i32(self.location.y_frac, "Location.Y_Frac")
        if not math.isfinite(self._length_mils):
            raise ValueError("PinLength must be finite")
        length_whole, length_frac = _split_coord_truncating_toward_zero(
            int(round(self._length_mils * 10000))
        )
        _checked_i16(length_whole, "PinLength")
        _checked_i32(length_frac, "PinLength_Frac")
        package_whole, package_frac = _split_coord_truncating_toward_zero(
            self.pin_package_length
        )
        _checked_i16(package_whole, "PinPackageLength")
        _checked_i32(package_frac, "PinPackageLength_Frac")
        self._validate_text_settings_numeric_state(
            "Name", self.name_settings, self._name_margin_mils
        )
        self._validate_text_settings_numeric_state(
            "Designator", self.designator_settings, self._designator_margin_mils
        )

    @staticmethod
    def _validate_text_settings_numeric_state(
        prefix: str,
        settings: PinTextSettings,
        margin_mils: float | None,
    ) -> None:
        if margin_mils is not None and not math.isfinite(margin_mils):
            raise ValueError(f"{prefix}_CustomPosition_Margin must be finite")
        if settings.font_id is not None:
            _checked_i16(settings.font_id, f"{prefix}_CustomFontID")
        if settings.color is not None:
            _checked_unsigned(settings.color, 0x7FFF_FFFF, f"{prefix}_CustomColor")
        for suffix, whole, frac in (
            (
                "CustomPosition_Margin",
                settings.position_margin,
                settings.position_margin_frac,
            ),
            (
                "CustomPosition_VerticalMargin",
                settings.position_vertical_margin,
                settings.position_vertical_margin_frac,
            ),
        ):
            if whole is not None:
                _checked_i16(whole, f"{prefix}_{suffix}")
            if frac is not None:
                _checked_i32(frac, f"{prefix}_{suffix}_Frac")

    def _serialize_text_header_fields(self, record: dict[str, Any]) -> None:
        self._serialize_managed_optional_int(
            record,
            "OwnerPartId",
            ["OwnerPartId", "OWNERPARTID"],
            self.owner_part_id,
            self._source_owner_part_id,
        )
        self._serialize_managed_optional_int(
            record,
            "OwnerPartDisplayMode",
            ["OwnerPartDisplayMode", "OWNERPARTDISPLAYMODE"],
            self.owner_part_display_mode,
            self._source_owner_part_display_mode,
        )
        self._serialize_pin_param_int(
            record,
            "FormalType",
            int(self.formal_type),
            int(self._source_formal_type),
        )
        self._serialize_pin_param_int(
            record,
            "PinConglomerate",
            self._text_pin_conglomerate(),
            self._source_pin_conglomerate,
            force=self._graphically_locked_dirty,
        )

    def _serialize_pin_param_int(
        self,
        record: dict[str, object],
        field: str,
        value: int,
        source: int,
        *,
        force: bool = False,
    ) -> None:
        if self._raw_record is not None and value == source and not force:
            return
        serializer = AltiumSerializer()
        serializer.remove_field(record, field)
        if value != 0:
            serializer.write_int(record, field, value, self._raw_record, force=True)

    def _text_pin_conglomerate(self) -> int:
        return (
            (self.orientation.value & 0x03)
            | (0x04 if self.is_hidden else 0)
            | (0x08 if self.show_name else 0)
            | (0x10 if self.show_designator else 0)
            | (0x20 if self.is_not_accessible else 0)
            | (0x40 if self.graphically_locked else 0)
            | (0x80 if self.owner_index_additional_list else 0)
        )

    def _serialize_text_geometry_fields(self, record: dict[str, Any]) -> None:
        self._serialize_text_length_fields(record)
        x_frac = self.location.x_frac or (
            self.location_x_frac if self.location_x_frac is not None else 0
        )
        y_frac = self.location.y_frac or (
            self.location_y_frac if self.location_y_frac is not None else 0
        )
        self._serialize_pin_coord(
            record,
            "Location.X",
            "Location.X_Frac",
            self.location.x,
            x_frac,
            self._source_location.x,
            self._source_location.x_frac,
        )
        self._serialize_pin_coord(
            record,
            "Location.Y",
            "Location.Y_Frac",
            self.location.y,
            y_frac,
            self._source_location.y,
            self._source_location.y_frac,
        )

    def _serialize_pin_coord(
        self,
        record: dict[str, object],
        whole_field: str,
        frac_field: str,
        whole: int,
        frac: int,
        source_whole: int,
        source_frac: int,
    ) -> None:
        if (
            self._raw_record is not None
            and whole == source_whole
            and frac == source_frac
        ):
            return
        serializer = AltiumSerializer()
        serializer.remove_field(record, whole_field)
        serializer.remove_field(record, frac_field)
        if whole != 0:
            serializer.write_int(
                record, whole_field, whole, self._raw_record, force=True
            )
        if frac != 0:
            serializer.write_int(record, frac_field, frac, self._raw_record, force=True)

    def _serialize_text_length_fields(self, record: dict[str, Any]) -> None:
        if (
            self._raw_record is not None
            and self._length_mils == self._source_length_mils
        ):
            return
        serializer = AltiumSerializer()
        serializer.remove_field(record, "PinLength")
        serializer.remove_field(record, "PinLength_Frac")
        if self._length_mils == 0:
            return
        internal_coord = int(round(self._length_mils * 10000))
        length_whole, length_frac = _split_coord_truncating_toward_zero(internal_coord)
        if length_whole != 0:
            serializer.write_int(
                record, "PinLength", length_whole, self._raw_record, force=True
            )
        if length_frac != 0:
            serializer.write_int(
                record,
                "PinLength_Frac",
                length_frac,
                self._raw_record,
                force=True,
            )

    def _serialize_text_identity_fields(self, record: dict[str, Any]) -> None:
        serializer = AltiumSerializer()
        for field, value, source, present, used_utf8 in (
            (
                "Name",
                self.name,
                self._source_name,
                self._has_name,
                self._used_utf8_name,
            ),
            (
                "Designator",
                self.designator,
                self._source_designator,
                self._has_designator,
                self._used_utf8_designator,
            ),
        ):
            if self._raw_record is not None and value == source:
                continue
            if not value:
                _remove_case_insensitive(record, field, f"%UTF8%{field}")
                continue
            raw_fallback = _get_case_insensitive(self._raw_record or {}, field)
            if used_utf8 and raw_fallback is not None:
                record[field] = str(raw_fallback)
            write_dynamic_string_field(
                serializer,
                record,
                field,
                value,
                raw_record=self._raw_record,
                used_utf8_sidecar=used_utf8,
                was_present=present,
                force=True,
            )
        self._serialize_pin_param_int(record, "Color", self.color, self._source_color)
        self._serialize_pin_param_int(
            record,
            "Electrical",
            self.electrical.value,
            self._source_electrical.value,
        )

    def _serialize_text_symbol_fields(self, record: dict[str, Any]) -> None:
        for field, value, source in (
            (
                "SymBol_InnerEdge",
                int(self.symbol_inner_edge),
                int(self._source_symbol_inner_edge),
            ),
            (
                "SymBol_OuterEdge",
                int(self.symbol_outer_edge),
                int(self._source_symbol_outer_edge),
            ),
            (
                "SymBol_Inner",
                int(self.symbol_inner),
                int(self._source_symbol_inner),
            ),
            (
                "SymBol_Outer",
                int(self.symbol_outer),
                int(self._source_symbol_outer),
            ),
            (
                "SymBol_LineWidth",
                self.symbol_line_width.value,
                self._source_symbol_line_width.value,
            ),
        ):
            self._serialize_pin_param_int(record, field, value, source)

    def _serialize_text_swap_and_metadata(self, record: dict[str, Any]) -> None:
        self._serialize_pin_ordinary_string(
            record, "SwapIdPin", self.swap_id_pin, self._source_swap_id_pin
        )
        self._serialize_pin_ordinary_string(
            record,
            "SwapIDPart",
            self.swap_id_part_and_pin,
            self._source_swap_id_part_and_pin,
            dynamic_import=True,
        )
        self._serialize_pin_ordinary_string(
            record,
            "DefaultValue",
            self.default_value,
            self._source_default_value,
            dynamic_import=True,
        )
        self._serialize_pin_ordinary_string(
            record, "SwapIdPair", self.swap_id_pair, self._source_swap_id_pair
        )
        self._serialize_pin_description(record)
        self._serialize_pin_package_and_delay(record)
        self._serialize_pin_contextual_unique_id(record)
        self._serialize_alternate_pin_function_state(record)

    def _serialize_pin_description(self, record: dict[str, object]) -> None:
        serializer = AltiumSerializer()
        if self._raw_record is None or self.description != self._source_description:
            if not self.description:
                _remove_case_insensitive(record, "Description", "%UTF8%Description")
            else:
                raw_description = _get_case_insensitive(
                    self._raw_record or {}, "Description"
                )
                if self._used_utf8_description and raw_description is not None:
                    record["Description"] = str(raw_description)
                write_dynamic_string_field(
                    serializer,
                    record,
                    "Description",
                    self.description,
                    raw_record=self._raw_record,
                    used_utf8_sidecar=self._used_utf8_description,
                    was_present=self._has_description,
                    force=True,
                )

    def _serialize_pin_package_and_delay(self, record: dict[str, object]) -> None:
        serializer = AltiumSerializer()
        package_whole, package_frac = _split_coord_truncating_toward_zero(
            self.pin_package_length
        )
        source_package_whole, source_package_frac = _split_coord_truncating_toward_zero(
            self._source_pin_package_length
        )
        self._serialize_pin_coord(
            record,
            "PinPackageLength",
            "PinPackageLength_Frac",
            package_whole,
            package_frac,
            source_package_whole,
            source_package_frac,
        )
        if (
            self._raw_record is None
            or self.propagation_delay != self._source_propagation_delay
        ):
            serializer.remove_field(record, "PinPropagationDelay")
            if self.propagation_delay != 0.0:
                serializer.write_str(
                    record,
                    "PinPropagationDelay",
                    _format_pin_delay(self.propagation_delay),
                    None,
                    force=True,
                )

    def _serialize_pin_contextual_unique_id(self, record: dict[str, object]) -> None:
        if self.unique_id and (
            self._raw_record is not None
            or self.parent is not None
            or self._bound_schematic_context is not None
        ):
            record["UniqueID"] = self.unique_id

    def _serialize_alternate_pin_function_state(
        self, record: dict[str, object]
    ) -> None:
        self._serialize_pin_param_bool(
            record,
            "HidePinNameAsFunction",
            self.hide_name_as_function,
            self._source_hide_name_as_function,
        )
        self._serialize_alternate_pin_functions(
            record,
            "PinSelectedFunctionsCount",
            "PinSelectedFunction",
            self.selected_functions,
            self._source_selected_functions,
        )
        self._serialize_alternate_pin_functions(
            record,
            "PinDefinedFunctionsCount",
            "PinDefinedFunction",
            self.defined_functions,
            self._source_defined_functions,
        )
        self._serialize_pin_ordinary_string(
            record,
            "PinSymbolicName",
            self.symbolic_name,
            self._source_symbolic_name,
        )
        self._serialize_pin_param_bool(
            record,
            "ShowPinSymbolicNameAsFunction",
            self.show_symbolic_name_as_function,
            self._source_show_symbolic_name_as_function,
        )

    def _serialize_pin_param_bool(
        self,
        record: dict[str, object],
        field: str,
        value: bool,
        source: bool,
    ) -> None:
        if self._raw_record is not None and value == source:
            return
        serializer = AltiumSerializer()
        serializer.remove_field(record, field)
        if value:
            serializer.write_bool(record, field, True, None, force=True)

    def _serialize_alternate_pin_functions(
        self,
        record: dict[str, object],
        count_field: str,
        item_prefix: str,
        values: list[str],
        source: list[str],
    ) -> None:
        if self._raw_record is not None and values == source:
            return
        if len(values) > MAX_INDEXED_ITEMS_PER_RECORD:
            raise ValueError(
                f"{count_field} exceeds {MAX_INDEXED_ITEMS_PER_RECORD} entries"
            )
        serializer = AltiumSerializer()
        serializer.remove_field(record, count_field)
        for key in tuple(record):
            if _is_indexed_field(key, item_prefix):
                record.pop(key)
        if not values:
            return
        serializer.write_int(record, count_field, len(values), None, force=True)
        for index, value in enumerate(values, start=1):
            if value:
                serializer.write_str(
                    record, f"{item_prefix}{index}", value, None, force=True
                )

    def _serialize_pin_ordinary_string(
        self,
        record: dict[str, object],
        field: str,
        value: str,
        source: str,
        *,
        dynamic_import: bool = False,
    ) -> None:
        if self._raw_record is not None and value == source:
            return
        serializer = AltiumSerializer()
        if dynamic_import:
            _remove_case_insensitive(record, field, f"%UTF8%{field}")
        else:
            serializer.remove_field(record, field)
        if value:
            serializer.write_str(record, field, value, self._raw_record, force=True)

    def _serialize_text_visibility_fields(self, record: dict[str, Any]) -> None:
        for field, changed in (
            ("Orientation", self.orientation != self._source_orientation),
            ("ShowName", self.show_name != self._source_show_name),
            (
                "ShowDesignator",
                self.show_designator != self._source_show_designator,
            ),
            ("IsHidden", self.is_hidden != self._source_is_hidden),
        ):
            if changed:
                AltiumSerializer().remove_field(record, field)

    def _serialize_text_settings_fields(self, record: dict[str, Any]) -> None:
        for prefix, settings, margin_mils, source_state in (
            (
                "Name",
                self.name_settings,
                self._name_margin_mils,
                self._source_name_settings_state,
            ),
            (
                "Designator",
                self.designator_settings,
                self._designator_margin_mils,
                self._source_designator_settings_state,
            ),
        ):
            state = _pin_text_settings_state(settings, margin_mils)
            if self._raw_record is not None and state == source_state:
                continue
            self._remove_pin_text_settings_fields(record, prefix)
            _write_pin_text_settings(
                record,
                prefix=prefix,
                settings=settings,
                margin_mils=margin_mils,
                font_manager=self._font_manager,
            )

    @staticmethod
    def _remove_pin_text_settings_fields(
        record: dict[str, object], prefix: str
    ) -> None:
        exact = {
            f"pin{prefix}_positionconglomerate".casefold(),
            f"{prefix}_customposition_margin".casefold(),
            f"{prefix}_customposition_margin_frac".casefold(),
            f"{prefix}_customposition_verticalmargin".casefold(),
            f"{prefix}_customposition_verticalmargin_frac".casefold(),
            f"{prefix}_customfontid".casefold(),
            f"{prefix}_customcolor".casefold(),
            f"{prefix}fontmode".casefold(),
            f"{prefix}positionmode".casefold(),
            f"{prefix}customrotationrelative".casefold(),
            f"{prefix}customrotationanchor".casefold(),
            f"{prefix}custompositionmargin".casefold(),
            f"{prefix}custompositionmarginfrac".casefold(),
            f"{prefix}customfontid".casefold(),
            f"{prefix}customcolor".casefold(),
        }
        for key in tuple(record):
            if key.casefold() in exact:
                record.pop(key)

    def _serialize_binary(self) -> bytes:
        """
        Serialize PIN to binary format.

        Binary format based on native pin export format.
        """
        data = bytearray()

        # Byte 0: RECORD instruction (single byte)
        data.append(0x02)

        # Bytes 1-4: OwnerIndex (int32 LE)
        data.extend(pack("<i", _checked_i32(self.owner_index, "OwnerIndex")))

        # Bytes 5-6: OwnerPartId (int16 LE)
        owner_part = self.owner_part_id if self.owner_part_id is not None else -1
        data.extend(pack("<h", _checked_i16(owner_part, "OwnerPartId")))

        # Byte 7: OwnerPartDisplayMode
        display_mode = (
            self.owner_part_display_mode
            if self.owner_part_display_mode is not None
            else 0
        )
        data.append(_checked_unsigned(display_mode, 0xFF, "OwnerPartDisplayMode"))

        # Bytes 8-11: Symbol decorations (4 bytes)
        data.append(int(self.symbol_inner_edge))
        data.append(int(self.symbol_outer_edge))
        data.append(int(self.symbol_inner))
        data.append(int(self.symbol_outer))

        # Description (Pascal string)
        self._append_binary_pascal(
            data, self.description, self._source_description, "Description"
        )

        # FormalType enum value
        data.append(int(self.formal_type))

        # Electrical type
        data.append(self.electrical.value)

        # PinConglomerate
        conglomerate = (
            (self.orientation.value & 0x03)
            | (0x04 if self.is_hidden else 0)
            | (0x08 if self.show_name else 0)
            | (0x10 if self.show_designator else 0)
            | (0x20 if self.is_not_accessible else 0)
            | (0x40 if self.graphically_locked else 0)
            | (0x80 if self.owner_index_additional_list else 0)
        )
        data.append(conglomerate)

        # Pin length (int16 LE) - reconstruct from _length_mils
        # Binary format stores length in 10-mil units (no fractional component)
        length_10mil = _binary_coord_whole(
            self.length,
            self.pin_length_frac or 0,
        )
        data.extend(pack("<h", _checked_i16(length_10mil, "PinLength")))

        # X, Y coordinates (int16 LE each)
        data.extend(
            pack(
                "<h",
                _checked_i16(
                    _binary_coord_whole(self.location.x, self.location.x_frac),
                    "Location.X",
                ),
            )
        )
        data.extend(
            pack(
                "<h",
                _checked_i16(
                    _binary_coord_whole(self.location.y, self.location.y_frac),
                    "Location.Y",
                ),
            )
        )

        # Color (int32 LE)
        data.extend(pack("<I", _checked_unsigned(self.color, 0xFFFF_FFFF, "Color")))

        # Name (Pascal string)
        self._append_binary_pascal(data, self.name, self._source_name, "Name")

        # Designator (Pascal string)
        self._append_binary_pascal(
            data, self.designator, self._source_designator, "Designator"
        )

        # SwapIdPin (Pascal string)
        self._append_binary_pascal(
            data, self.swap_id_pin, self._source_swap_id_pin, "SwapIdPin"
        )

        # SwapIDPart (Pascal string) - format: "{part}|&|{sequence}"
        self._append_binary_pascal(
            data,
            self.swap_id_part_and_pin,
            self._source_swap_id_part_and_pin,
            "SwapIDPart",
        )

        # DefaultValue (Pascal string)
        self._append_binary_pascal(
            data, self.default_value, self._source_default_value, "DefaultValue"
        )

        return bytes(data)

    def get_hot_spot(self) -> CoordPoint:
        """
        Calculate the pin's electrical connection point (hot spot).

        In Altium, the pin's location is where it attaches to the symbol body (inside).
        The hot spot is at location + length in the direction of orientation,
        which is where wires connect (outside the symbol).

        Returns:
            CoordPoint of the pin's electrical connection point (tip/hot spot)
        """
        # Preserve SchDoc sub-unit precision: location carries x_frac/y_frac and
        # pin length carries PinLength_Frac. Native SVG line endpoints include
        # this fractional information (e.g. x=392.5 + len=7.5 -> x2=400.0).
        scale = 100000
        x_total = self.location.x * scale + self.location.x_frac
        y_total = self.location.y * scale + self.location.y_frac
        length_total = self.length * scale + (self.pin_length_frac or 0)

        if self.orientation == Rotation90.DEG_0:  # Right
            x_total += length_total
        elif self.orientation == Rotation90.DEG_90:  # Up
            y_total += length_total
        elif self.orientation == Rotation90.DEG_180:  # Left
            x_total -= length_total
        elif self.orientation == Rotation90.DEG_270:  # Down
            y_total -= length_total

        return CoordPoint(
            x_total // scale,
            y_total // scale,
            x_total % scale,
            y_total % scale,
        )

    @property
    def connection_point(self) -> tuple[int, int]:
        """
        Pin connection point (wire side / hot spot) as tuple.

                Convenience property delegating to get_hot_spot(). Returns `(x, y)`
                in internal 10-mil units.
        """
        cp = self.get_hot_spot()
        return (cp.x, cp.y)

    # Alias for get_hot_spot().
    def get_end_location(self) -> CoordPoint:
        """
        Alias for get_hot_spot().
        """
        return self.get_hot_spot()

    def _get_inner_symbols_text_offset(self) -> float:
        """
        Calculate total text offset caused by inner symbols.

        When inner symbols (SCHMITT, PULSE, etc.) or inner edge symbols (CLOCK)
        are present, the pin name text must be pushed further from body_end to
        avoid overlapping the symbol graphics.

        This implements the same logic as Altium's symbol drawing which calculates
        innerBounds by drawing symbols and getting their bounding box, then passes
        innerBounds to Altium's pin name position calculation.

        Note: Large symbols (SCHMITT, PULSE, etc.) can be assigned to either
        inner or inner_edge positions. Either way they push text by their width.

        Returns:
            Total offset in mils to add to margin for text positioning.
        """
        offset = 0.0

        # Inner symbol offset (symbols drawn inside the body)
        if self.symbol_inner != IeeeSymbol.NONE:
            offset += INNER_SYMBOL_TEXT_OFFSETS.get(self.symbol_inner, 0)

        # Inner edge symbol offset
        # Large symbols at inner_edge also push text (SCHMITT, PULSE, etc.)
        # Small symbols like CLOCK/DOT have smaller offsets
        if self.symbol_inner_edge != IeeeSymbol.NONE:
            # First check if it's a large symbol that pushes text significantly
            if self.symbol_inner_edge in INNER_SYMBOL_TEXT_OFFSETS:
                offset += INNER_SYMBOL_TEXT_OFFSETS[self.symbol_inner_edge]
            else:
                # Small inner_edge symbols (CLOCK, DOT)
                offset += INNER_EDGE_TEXT_OFFSETS.get(self.symbol_inner_edge, 0)

        # Native innerBounds expands further when Schmitt and Clock coexist.
        if (
            self.symbol_inner == IeeeSymbol.SCHMITT
            and self.symbol_inner_edge == IeeeSymbol.CLOCK
        ):
            offset += 4

        return offset

    def get_text_y_offset(self) -> float:
        """
        Get the Y offset for designator text due to IEEE symbol bounds expansion.

        When IEEE symbols extend beyond the default +/-3 pixel vertical bounds,
        the innerBounds rectangle expands and its center shifts. This shifts
        the designator text Y position for horizontal pins (DEG_0, DEG_180).
        1. Starting with pin's OwnBoundingRectangle (+/-300000 DXP = +/-3 pixels)
        2. Drawing inner/inner_edge symbols into a geometry group
        3. Getting the actual drawn bounds
        4. Union with initial bounds to get expanded innerBounds
        5. Using innerBounds center for text Y positioning

        For horizontal pins, symbols that extend beyond +/-3 pixels vertically
        shift the center, which shifts the designator Y position.

        Returns:
            Y offset in pixels to subtract from the designator Y position.
            Positive value means the center shifted upward (smaller SVG Y).
        """
        offset = 0.0

        # Check inner symbol for vertical bounds expansion
        if self.symbol_inner != IeeeSymbol.NONE:
            offset += INNER_SYMBOL_Y_OFFSETS.get(self.symbol_inner, 0)

        # Check inner edge symbol for vertical bounds expansion
        if self.symbol_inner_edge != IeeeSymbol.NONE:
            offset += INNER_SYMBOL_Y_OFFSETS.get(self.symbol_inner_edge, 0)

        return offset

    def _get_name_inner_bounds_shift(self) -> float:
        """
        Get the axis shift used for pin-name placement when inner bounds expand.

        Native pin-name placement for custom-margin PULSE labels on SchDoc pins
        tracks a half-pixel shifted innerBounds center, while default-positioned
        pulse names remain on the legacy integer anchor. Keep this separate from
        designator centering so the default IEEE-symbol cases stay stable.
        """
        offset = self.get_text_y_offset()
        if self._name_margin_mils is None:
            return offset
        if (
            self.symbol_inner == IeeeSymbol.PULSE
            or self.symbol_inner_edge == IeeeSymbol.PULSE
        ):
            return offset + 0.5
        return offset

    def _resolve_pin_stroke(self, ctx: _PaintSourceContext) -> str:
        """Resolve the pin line color, including component overrides."""
        if ctx.pin_color_override is not None:
            return color_to_hex(ctx.pin_color_override)
        if self.color:
            return color_to_hex(self.color)
        return ctx.default_stroke

    def _resolve_pin_name_render_spec(
        self,
        ctx: _PaintSourceContext,
        stroke: str,
    ) -> _PinTextRenderSpec | None:
        """Resolve font, color, width, margin, and rotation for the pin name."""
        if not (ctx.show_pin_names and self.show_name and self.name):
            return None

        name_settings = self.name_settings
        is_custom_font = (
            name_settings is not None
            and name_settings.font_mode == PinItemMode.CUSTOM
            and name_settings.font_id is not None
        )
        if (
            is_custom_font
            and name_settings is not None
            and name_settings.font_id is not None
        ):
            font_id = name_settings.font_id
            font_name, _, is_bold, is_italic, _ = ctx.get_font_info(font_id)
            font_size_px = ctx.get_font_size_for_width(font_id)
            line_height = ctx.get_font_line_height(font_id)
        else:
            font_name, font_size_px, is_bold, is_italic, _ = ctx.get_system_font_info()
            line_height = 10.0
            font_id = _pin_system_font_id(ctx)

        font_size = ctx.get_baseline_font_size(font_size_px)
        font_weight = "bold" if is_bold else None
        font_style = "italic" if is_italic else None
        if (
            name_settings
            and name_settings.font_mode == PinItemMode.CUSTOM
            # Altium uses the custom color, including black, in custom mode.
            and (name_settings.color != 0 or ctx._paint_ir_staging)
        ):
            fill = color_to_hex(name_settings.color)
        else:
            fill = stroke

        display_name = self.name
        from ._sch_native_text import split_overline_text

        clean_name, _ = split_overline_text(
            display_name,
            single_slash_negation=ctx.options.single_slash_negation,
        )
        text_width = _pin_text_width(
            ctx,
            clean_name,
            font_id=font_id,
            font_name=font_name,
            font_size_px=font_size_px,
            bold=is_bold,
            italic=is_italic,
            use_altium_algorithm=False,
        )

        margin = self._get_default_or_custom_margin(self._name_margin_mils, 5)
        margin += self._get_inner_symbols_text_offset()
        rotated = self._is_name_text_rotated(self._get_effective_orientation(ctx), ctx)
        return _PinTextRenderSpec(
            text=self.name,
            display_text=display_name,
            clean_text=clean_name,
            font_family=font_name,
            font_size_px=font_size_px,
            font_size=font_size,
            line_height=line_height,
            is_bold=is_bold,
            is_italic=is_italic,
            font_weight=font_weight,
            font_style=font_style,
            fill=fill,
            text_width=text_width,
            margin=margin,
            rotated=rotated,
            settings=name_settings,
        )

    def _get_default_or_custom_margin(
        self,
        margin_mils: float | None,
        default_margin: float,
    ) -> float:
        """Return the SVG-space margin for pin text."""
        if margin_mils is None:
            return default_margin
        return margin_mils / 10.0

    def _is_name_text_rotated(
        self,
        effective_orient: Rotation90,
        ctx: _PaintSourceContext,
    ) -> bool:
        """Return whether the pin name should render rotated."""
        if ctx.schlib_mode and not ctx.pin_text_follows_orientation:
            return False
        if effective_orient in (Rotation90.DEG_90, Rotation90.DEG_270):
            return self._vertical_pin_text_is_rotated(self.name_settings)
        return (
            effective_orient in (Rotation90.DEG_0, Rotation90.DEG_180)
            and self.name_settings is not None
            and self.name_settings.position_mode == PinItemMode.CUSTOM
            and self.name_settings.rotation == Rotation90.DEG_90
        )

    def _calculate_pin_name_position(
        self,
        body_end: tuple[float, float],
        ctx: _PaintSourceContext,
        spec: _PinTextRenderSpec,
    ) -> tuple[float, float, str | None]:
        """Calculate the pin-name anchor and optional rotation transform."""
        effective_orient = self._get_effective_orientation(ctx)
        name_inner_bounds_shift = self._get_name_inner_bounds_shift()
        horizontal_centering_offset = int((spec.font_size_px - 1) / 2)
        centering_offset = int(spec.font_size_px / 2)
        y_correction = self._calculate_pin_name_y_correction(body_end, spec)
        perpendicular_baseline_offset = spec.font_size_px
        perpendicular_baseline_half_offset = spec.font_size_px / 2.0

        if effective_orient == Rotation90.DEG_0:
            result = self._calculate_pin_name_position_right(
                body_end,
                spec,
                horizontal_centering_offset,
                y_correction,
                name_inner_bounds_shift,
            )
        elif effective_orient == Rotation90.DEG_90:
            result = self._calculate_pin_name_position_up(
                body_end,
                ctx,
                spec,
                horizontal_centering_offset,
                centering_offset,
                perpendicular_baseline_offset,
                name_inner_bounds_shift,
            )
        elif effective_orient == Rotation90.DEG_180:
            result = self._calculate_pin_name_position_left(
                body_end,
                spec,
                horizontal_centering_offset,
                y_correction,
                name_inner_bounds_shift,
            )
        else:
            result = self._calculate_pin_name_position_down(
                body_end,
                ctx,
                spec,
                horizontal_centering_offset,
                centering_offset,
                perpendicular_baseline_half_offset,
                name_inner_bounds_shift,
            )
        managed_y = self._managed_schlib_horizontal_name_baseline(
            body_end,
            ctx,
            spec,
            effective_orient,
        )
        return result if managed_y is None else (result[0], managed_y, result[2])

    def _managed_schlib_horizontal_name_baseline(
        self,
        body_end: tuple[float, float],
        ctx: _PaintSourceContext,
        spec: _PinTextRenderSpec,
        effective_orient: Rotation90,
    ) -> float | None:
        """Stage the plain horizontal SchLib name through Altium's pin name staging."""
        if not (
            ctx._paint_ir_staging
            and ctx.schlib_mode
            and not spec.rotated
            and effective_orient in (Rotation90.DEG_0, Rotation90.DEG_180)
            and self._managed_name_uses_plain_pin_bounds()
        ):
            return None
        point_size = round(
            spec.font_size_px
            / get_font_factor(spec.font_family, spec.is_bold, spec.is_italic)
        )
        return body_end[1] - point_size / 2.0 + int(spec.font_size_px)

    def _managed_name_uses_plain_pin_bounds(self) -> bool:
        settings = self.name_settings
        return (
            self.symbol_inner == IeeeSymbol.NONE
            and self.symbol_inner_edge == IeeeSymbol.NONE
            and (
                settings is None
                or (
                    not settings.position_vertical_margin
                    and not settings.position_vertical_margin_frac
                )
            )
        )

    def _calculate_pin_name_y_correction(
        self,
        body_end: tuple[float, float],
        spec: _PinTextRenderSpec,
    ) -> float:
        """Return the native pin-name centering correction for horizontal labels."""
        horizontal_centering_offset = int((spec.font_size_px - 1) / 2)
        body_y_mod_20 = int(round(body_end[1])) % 20
        if horizontal_centering_offset >= 8:
            return -1.0
        if horizontal_centering_offset >= 6:
            return 0.0
        if body_y_mod_20 == 5:
            return 0.5 if horizontal_centering_offset <= 3 else -0.5
        if body_y_mod_20 == 10:
            if horizontal_centering_offset <= 3:
                if (
                    len(spec.clean_text) > 30
                    and spec.font_family.lower().startswith("arial")
                    and spec.clean_text.isalnum()
                ):
                    return 0.5
                return 0.0
            return -0.5
        return 0.0

    def _calculate_pin_name_position_right(
        self,
        body_end: tuple[float, float],
        spec: _PinTextRenderSpec,
        horizontal_centering_offset: int,
        y_correction: float,
        name_inner_bounds_shift: float,
    ) -> tuple[float, float, str | None]:
        """Position the name for a right-pointing pin."""
        inner_bounds_offset = 2
        if spec.rotated:
            name_x = body_end[0] - spec.margin - int(spec.font_size_px / 2)
            name_y = body_end[1] + spec.text_width / 2
            return (
                name_x,
                name_y,
                "rotate(-90 "
                f"{_format_pin_rotation_number(name_x, digits=4)} "
                f"{_format_pin_rotation_number(name_y, digits=4)})",
            )
        name_x = body_end[0] - spec.margin - spec.text_width - inner_bounds_offset
        name_y = (
            body_end[1]
            + horizontal_centering_offset
            - name_inner_bounds_shift
            + y_correction
        )
        return (name_x, name_y, None)

    def _calculate_pin_name_position_up(
        self,
        body_end: tuple[float, float],
        ctx: _PaintSourceContext,
        spec: _PinTextRenderSpec,
        horizontal_centering_offset: int,
        centering_offset: int,
        perpendicular_baseline_offset: float,
        name_inner_bounds_shift: float,
    ) -> tuple[float, float, str | None]:
        """Position the name for an up-pointing pin."""
        use_native_90_tuning = ctx.rotation == 0 and not ctx.mirror
        vertical_margin = self._paint_ir_vertical_name_margin(ctx, spec)
        if spec.rotated:
            if use_native_90_tuning:
                name_x = (
                    body_end[0] + horizontal_centering_offset - name_inner_bounds_shift
                )
                name_y = body_end[1] + spec.text_width + spec.margin + 2
            else:
                name_x = body_end[0] + centering_offset
                name_y = body_end[1] + spec.text_width + spec.margin
            name_x -= vertical_margin
            return (
                name_x,
                name_y,
                "rotate(-90 "
                f"{_format_pin_rotation_number(name_x, digits=4)} "
                f"{_format_pin_rotation_number(name_y, digits=4)})",
            )

        name_x = body_end[0] - spec.text_width / 2 - vertical_margin
        name_y = body_end[1] + perpendicular_baseline_offset + spec.margin
        if use_native_90_tuning:
            name_y += 2 if self._name_margin_mils is not None else -3
        return (name_x, name_y, None)

    def _paint_ir_vertical_name_margin(
        self, ctx: _PaintSourceContext, spec: _PinTextRenderSpec
    ) -> float:
        settings = spec.settings
        if (
            not getattr(ctx, "_paint_ir_staging", False)
            or settings is None
            or settings.position_mode != PinItemMode.CUSTOM
        ):
            return 0.0
        # Source whole/fraction units follow the schematic 10 mil coordinate.
        whole = settings.position_vertical_margin or 0
        fraction = settings.position_vertical_margin_frac or 0
        return (whole + fraction / 100_000.0) * ctx.scale

    def _calculate_pin_name_position_left(
        self,
        body_end: tuple[float, float],
        spec: _PinTextRenderSpec,
        horizontal_centering_offset: int,
        y_correction: float,
        name_inner_bounds_shift: float,
    ) -> tuple[float, float, str | None]:
        """Position the name for a left-pointing pin."""
        inner_bounds_offset = 2
        if spec.rotated:
            name_x = body_end[0] + spec.margin + spec.font_size_px
            parent_orient = self._get_parent_orientation()
            if (
                self.orientation == Rotation90.DEG_180
                and parent_orient == Rotation90.DEG_90
                and self._name_margin_mils is not None
            ):
                name_x += spec.line_height - spec.font_size_px
            name_y = body_end[1] + spec.text_width / 2
            return (
                name_x,
                name_y,
                "rotate(-90 "
                f"{_format_pin_rotation_number(name_x, digits=4)} "
                f"{_format_pin_rotation_number(name_y, digits=4)})",
            )

        name_x = body_end[0] + spec.margin + inner_bounds_offset
        name_y = (
            body_end[1]
            + horizontal_centering_offset
            - name_inner_bounds_shift
            + y_correction
        )
        return (name_x, name_y, None)

    def _calculate_pin_name_position_down(
        self,
        body_end: tuple[float, float],
        ctx: _PaintSourceContext,
        spec: _PinTextRenderSpec,
        horizontal_centering_offset: int,
        centering_offset: int,
        perpendicular_baseline_half_offset: float,
        name_inner_bounds_shift: float,
    ) -> tuple[float, float, str | None]:
        """Position the name for a down-pointing pin."""
        use_native_270_tuning = ctx.rotation == 0 and not ctx.mirror
        if spec.rotated:
            if use_native_270_tuning:
                name_x = (
                    body_end[0] + horizontal_centering_offset - name_inner_bounds_shift
                )
                name_y = body_end[1] - spec.margin - 2
            else:
                name_x = body_end[0] + centering_offset
                name_y = body_end[1] - spec.margin
            return (
                name_x,
                name_y,
                "rotate(-90 "
                f"{_format_pin_rotation_number(name_x, digits=4)} "
                f"{_format_pin_rotation_number(name_y, digits=4)})",
            )

        vertical_half_offset = perpendicular_baseline_half_offset
        name_x = body_end[0] - spec.text_width / 2
        if self._name_margin_mils is None:
            name_y = body_end[1] - vertical_half_offset
        else:
            name_y = body_end[1] - (vertical_half_offset + spec.margin)
        return (name_x, name_y, None)

    def _resolve_pin_designator_render_spec(
        self,
        ctx: _PaintSourceContext,
        stroke: str,
    ) -> _PinTextRenderSpec | None:
        """Resolve font, color, width, margin, and rotation for the designator."""
        if not (ctx.show_pin_numbers and self.show_designator and self.designator):
            return None

        designator_settings = self.designator_settings
        is_custom_font = (
            designator_settings is not None
            and designator_settings.font_mode == PinItemMode.CUSTOM
            and designator_settings.font_id is not None
        )
        if (
            is_custom_font
            and designator_settings is not None
            and designator_settings.font_id is not None
        ):
            font_id = designator_settings.font_id
            font_name, _, is_bold, is_italic, _ = ctx.get_font_info(font_id)
            font_size_px = ctx.get_font_size_for_width(font_id)
        else:
            font_name, font_size_px, is_bold, is_italic, _ = ctx.get_system_font_info()
            font_id = _pin_system_font_id(ctx)

        font_size = ctx.get_baseline_font_size(font_size_px)
        font_weight = "bold" if is_bold else None
        font_style = "italic" if is_italic else None
        text_width = _pin_text_width(
            ctx,
            self.designator,
            font_id=font_id,
            font_name=font_name,
            font_size_px=font_size_px,
            bold=is_bold,
            italic=is_italic,
        )
        if (
            designator_settings
            and designator_settings.font_mode == PinItemMode.CUSTOM
            # Altium uses the custom color, including black, in custom mode.
            and (designator_settings.color != 0 or ctx._paint_ir_staging)
        ):
            fill = color_to_hex(designator_settings.color)
        else:
            fill = stroke

        rotated = self._is_designator_text_rotated(ctx)
        margin = self._get_default_or_custom_margin(self._designator_margin_mils, 8)
        return _PinTextRenderSpec(
            text=self.designator,
            display_text=self.designator,
            clean_text=self.designator,
            font_family=font_name,
            font_size_px=font_size_px,
            font_size=font_size,
            line_height=font_size_px,
            is_bold=is_bold,
            is_italic=is_italic,
            font_weight=font_weight,
            font_style=font_style,
            fill=fill,
            text_width=text_width,
            margin=margin,
            rotated=rotated,
            settings=designator_settings,
        )

    def _is_designator_text_rotated(self, ctx: _PaintSourceContext) -> bool:
        """Return whether the pin designator should render rotated."""
        if ctx.schlib_mode and not ctx.pin_text_follows_orientation:
            return False
        if self.orientation in (Rotation90.DEG_90, Rotation90.DEG_270):
            return self._vertical_pin_text_is_rotated(self.designator_settings)
        return (
            self.orientation in (Rotation90.DEG_0, Rotation90.DEG_180)
            and self.designator_settings is not None
            and self.designator_settings.position_mode == PinItemMode.CUSTOM
            and self.designator_settings.rotation == Rotation90.DEG_90
        )

    def _get_designator_baseline_offset(
        self,
        ctx: _PaintSourceContext,
        font_size_px: float,
    ) -> float:
        """Return the SVG baseline offset for designator text."""
        return font_size_px

    def _get_designator_descent_offset(self, spec: _PinTextRenderSpec) -> int:
        """Return the bottom-alignment descent offset for designators."""
        font_factor = get_font_factor(spec.font_family, spec.is_bold, spec.is_italic)
        if font_factor >= 1.0:
            return 1
        pt = spec.font_size_px / font_factor
        return max(1, round((1 - font_factor) * pt + 0.5))

    def _get_pin_designator_anchor(
        self,
        body_end: tuple[float, float],
        effective_orient: Rotation90,
        margin: float,
    ) -> tuple[float, float]:
        """Return the rotated base anchor for the designator algorithm."""
        if effective_orient == Rotation90.DEG_0:
            return (body_end[0] + margin, body_end[1])
        if effective_orient == Rotation90.DEG_90:
            return (body_end[0], body_end[1] - margin)
        if effective_orient == Rotation90.DEG_180:
            return (body_end[0] - margin, body_end[1])
        return (body_end[0], body_end[1] + margin)

    def _calculate_pin_designator_position(
        self,
        effective_orient: Rotation90,
        spec: _PinTextRenderSpec,
        base_x: float,
        base_y: float,
        baseline_offset: float,
        descent_offset: int,
    ) -> tuple[float, float, str | None]:
        """Apply native alignment rules to the designator anchor."""
        y_offset = self.get_text_y_offset()
        if effective_orient == Rotation90.DEG_0:
            if spec.rotated:
                desig_x = base_x + baseline_offset
                desig_y = base_y
                return (
                    desig_x,
                    desig_y,
                    "rotate(-90 "
                    f"{_format_pin_rotation_number(desig_x, digits=4)} "
                    f"{_format_pin_rotation_number(desig_y, digits=4)})",
                )
            return (base_x, base_y - descent_offset - y_offset, None)

        if effective_orient == Rotation90.DEG_90:
            if spec.rotated:
                desig_x = base_x - descent_offset
                desig_y = base_y
                return (
                    desig_x,
                    desig_y,
                    "rotate(-90 "
                    f"{_format_pin_rotation_number(desig_x, digits=4)} "
                    f"{_format_pin_rotation_number(desig_y, digits=4)})",
                )
            desig_x = base_x - spec.text_width
            desig_y = base_y - DESIGNATOR_PERPENDICULAR_OFFSET
            if self._designator_margin_mils is None:
                desig_y += baseline_offset
            elif spec.font_family == "Times New Roman" and baseline_offset == int(
                spec.font_size_px
            ):
                desig_y += 1
            return (desig_x, desig_y, None)

        if effective_orient == Rotation90.DEG_180:
            if spec.rotated:
                desig_x = base_x - DESIGNATOR_PERPENDICULAR_OFFSET
                if spec.font_family == "Times New Roman":
                    desig_x += 1
                desig_y = base_y
                return (
                    desig_x,
                    desig_y,
                    "rotate(-90 "
                    f"{_format_pin_rotation_number(desig_x, digits=4)} "
                    f"{_format_pin_rotation_number(desig_y, digits=4)})",
                )
            return (base_x - spec.text_width, base_y - descent_offset - y_offset, None)

        if spec.rotated:
            desig_x = base_x
            if self._get_parent_orientation() in (Rotation90.DEG_0, Rotation90.DEG_180):
                desig_x -= descent_offset
            desig_y = base_y + spec.text_width
            return (
                desig_x,
                desig_y,
                "rotate(-90 "
                f"{_format_pin_rotation_number(desig_x, digits=4)} "
                f"{_format_pin_rotation_number(desig_y, digits=4)})",
            )
        return (base_x - spec.text_width, base_y + baseline_offset, None)

    def _apply_pin_designator_rotated_component_adjustments(
        self,
        effective_orient: Rotation90,
        spec: _PinTextRenderSpec,
        desig_x: float,
        desig_y: float,
        desig_transform: str | None,
        descent_offset: int,
    ) -> tuple[float, str | None]:
        """Apply the remaining rotated-component tweaks to the designator anchor."""
        parent_orient = self._get_parent_orientation()
        if (
            spec.rotated
            and self.orientation in (Rotation90.DEG_90, Rotation90.DEG_270)
            and parent_orient in (Rotation90.DEG_90, Rotation90.DEG_270)
        ):
            if effective_orient == Rotation90.DEG_90:
                desig_x -= DESIGNATOR_PERPENDICULAR_OFFSET - descent_offset
            else:
                desig_x -= DESIGNATOR_PERPENDICULAR_OFFSET
            if desig_transform is not None:
                desig_transform = (
                    "rotate(-90 "
                    f"{_format_pin_rotation_number(desig_x, digits=4)} "
                    f"{_format_pin_rotation_number(desig_y, digits=4)})"
                )

        if (
            spec.rotated
            and spec.settings is not None
            and spec.settings.position_mode == PinItemMode.DEFAULT
            and spec.settings.font_mode != PinItemMode.CUSTOM
            and self.orientation in (Rotation90.DEG_90, Rotation90.DEG_270)
            and parent_orient in (Rotation90.DEG_90, Rotation90.DEG_270)
        ):
            desig_x += 1
            if desig_transform is not None:
                desig_transform = (
                    "rotate(-90 "
                    f"{_format_pin_rotation_number(desig_x, digits=4)} "
                    f"{_format_pin_rotation_number(desig_y, digits=4)})"
                )
        return (desig_x, desig_transform)

    def _get_effective_orientation(self, ctx: _PaintSourceContext) -> Rotation90:
        """
        Calculate effective pin orientation after component transforms.

        The stored pin orientation is relative to the component.
        Component rotation and mirror modify the effective world-space orientation.

        Transform order:
        1. Start with pin's stored orientation
        2. If component is mirrored, flip horizontal axis (DEG_0 -> DEG_180)
        3. Add component rotation

        As Altium reports a pin's orientation.
        """
        # Start with stored orientation
        orientation = self.orientation.value  # 0, 1, 2, 3

        # If component is mirrored, flip the horizontal axis
        # DEG_0 (right) -> DEG_180 (left)
        # DEG_90 (up) and DEG_270 (down) stay same but are flipped side
        if ctx.mirror:
            if orientation == 0:
                orientation = 2  # DEG_0 -> DEG_180
            elif orientation == 2:
                orientation = 0  # DEG_180 -> DEG_0

        # Add component rotation (ctx.rotation is in degrees: 0, 90, 180, 270)
        rotation_steps = ctx.rotation // 90
        orientation = (orientation + rotation_steps) % 4

        return Rotation90(orientation)

    # =========================================================================
    # IEEE Symbol Rendering Methods
    # =========================================================================
    # Implements pin decoration symbols per IEEE standard.

    def _get_parent_orientation(self) -> Rotation90:
        """
        Return the parent component orientation when present.
        """
        parent_orient_raw = getattr(
            getattr(self, "parent", None), "orientation", Rotation90.DEG_0
        )
        try:
            return Rotation90(int(parent_orient_raw))
        except (ValueError, TypeError):
            return Rotation90.DEG_0

    def _vertical_pin_text_is_rotated(self, settings: "PinTextSettings | None") -> bool:
        """
        Determine native rotation for text attached to a vertical pin.

        Custom text anchored to the component uses the component orientation as
        the zero-degree reference, so unrotated components keep that text
        horizontal in native SVG.
        """
        if settings is None:
            return True
        if settings.position_mode == PinItemMode.DEFAULT:
            return True
        if (
            settings.position_mode == PinItemMode.CUSTOM
            and settings.rotation == Rotation90.DEG_0
        ):
            if settings.rotation_anchor == PinTextAnchor.COMPONENT:
                return self._get_parent_orientation() in (
                    Rotation90.DEG_90,
                    Rotation90.DEG_270,
                )
            return True
        return False

    @staticmethod
    def _rotate_schematic_delta(
        dx: float,
        dy: float,
        rotation: Rotation90,
    ) -> tuple[float, float]:
        """
        Rotate a schematic-space delta around the origin.
        """
        if rotation == Rotation90.DEG_0:
            return (dx, dy)
        if rotation == Rotation90.DEG_90:
            return (-dy, dx)
        if rotation == Rotation90.DEG_180:
            return (-dx, -dy)
        return (dy, -dx)

    # =========================================================================
    # Symbol Drawing Primitives
    # =========================================================================

    def __repr__(self) -> str:
        return (
            f"<AltiumSchPin {self.designator}:{self.name} "
            f"at ({self.x_mils}, {self.y_mils}) mils, "
            f"{self.electrical_name}, {self.orientation_name}>"
        )

    def format_info(self, indent: str = "  ") -> str:
        """
        Format pin information for display.

        Returns:
            Multi-line string with all pin properties
        """
        lines = [
            f"{indent}PIN: {self.designator} - '{self.name}'",
            f"{indent}  Position: ({self.x_mils}, {self.y_mils}) mils",
            f"{indent}  Length: {self.length_mils} mils",
            f"{indent}  Orientation: {self.orientation_name}",
            f"{indent}  Electrical: {self.electrical_name}",
            f"{indent}  Visible: name={self.show_name}, desig={self.show_designator}, hidden={self.is_hidden}",
        ]

        if self.description:
            lines.append(f"{indent}  Description: {self.description}")

        # Symbol decorations
        decorations = []
        if self.symbol_inner != IeeeSymbol.NONE:
            decorations.append(
                f"inner={IEEE_SYMBOL_NAMES.get(self.symbol_inner, str(self.symbol_inner))}"
            )
        if self.symbol_outer != IeeeSymbol.NONE:
            decorations.append(
                f"outer={IEEE_SYMBOL_NAMES.get(self.symbol_outer, str(self.symbol_outer))}"
            )
        if self.symbol_inner_edge != IeeeSymbol.NONE:
            decorations.append(
                "inner_edge="
                f"{IEEE_SYMBOL_NAMES.get(self.symbol_inner_edge, str(self.symbol_inner_edge))}"
            )
        if self.symbol_outer_edge != IeeeSymbol.NONE:
            decorations.append(
                "outer_edge="
                f"{IEEE_SYMBOL_NAMES.get(self.symbol_outer_edge, str(self.symbol_outer_edge))}"
            )

        if decorations:
            lines.append(f"{indent}  Symbols: {', '.join(decorations)}")

        return "\n".join(lines)
