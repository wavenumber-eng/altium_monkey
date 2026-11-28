"""
Shared helpers for SchLib pin auxiliary streams.
"""

from __future__ import annotations

import math
import re
import struct
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, TypedDict, cast

from .altium_pintextdata_modifier import PinTextData, PinTextPosition
from ._sch_managed_numeric import split_coord_toward_zero
from .altium_record_types import CoordPoint
from .altium_sch_auxiliary_codec import (
    SchAuxiliaryEntry,
    SchAuxiliaryStreamError,
    _decode_managed_auxiliary_stream,
    _try_parse_managed_i32,
    encode_auxiliary_stream,
)
from .altium_sch_enums import (
    PinItemMode,
    PinTextAnchor,
    PinTextOrientation,
    SymbolLineWidth,
)

if TYPE_CHECKING:
    from .altium_record_sch__pin import AltiumSchPin, PinTextSettings


class _PinTextContext(TypedDict):
    pintextdata_designator: str
    name_font_id: int
    designator_font_id: int
    name_color: int
    designator_color: int
    name_rotation: int
    designator_rotation: int
    name_ref_to_comp: bool
    des_ref_to_comp: bool
    name_needs_position: bool
    des_needs_position: bool
    name_margin_mils: float
    des_margin_mils: float
    name_has_custom_font: bool
    des_has_custom_font: bool


def build_pintextdata_stream_for_pins(
    pins: Sequence["AltiumSchPin"],
    *,
    resolve_font_id: Callable[["PinTextSettings"], int],
) -> bytes | None:
    """
    Build a SchLib ``PinTextData`` stream from live pin objects.

    This mirrors the current authoring-side binary layout used for generated
    libraries so new-object save paths and extracted-symbol save paths can share
    one implementation.
    """
    pins_with_pintextdata = [
        (pin_index, pin) for pin_index, pin in enumerate(pins) if pin.needs_pintextdata
    ]
    if not pins_with_pintextdata:
        return None

    entries: list[tuple[str, bytes]] = []

    # Altium keys each PinTextData record by the pin's full symbol-list index,
    # not by a dense index over only customized pins.
    for pin_index, pin in pins_with_pintextdata:
        ctx = _resolve_pintext_context(
            pin,
            pin_index,
            resolve_name_font_id=resolve_font_id,
            resolve_designator_font_id=resolve_font_id,
        )
        attrs = _build_pintext_attrs(ctx)
        entries.append((str(ctx["pintextdata_designator"]), attrs))

    return encode_auxiliary_stream("PinTextData", entries)


def build_pinfrac_stream_for_pins(pins: Sequence["AltiumSchPin"]) -> bytes | None:
    """
    Build a SchLib ``PinFrac`` stream from live pin objects.

    Altium writes one entry for each pin whose location or length has a
    fraction below 10 mils: the entry name is the pin's decimal index in the
    symbol's pin list and its data is the X, Y, and length fractions as three
    little-endian int32 values (Altium's exporter library V5.
    AddPinFractionalPartsData, WritePinsExtendedData).
    """
    entries: list[tuple[str, bytes]] = []
    for pin_idx, pin in enumerate(pins):
        # Match the binary whole split. Legacy fallback-only fractions were not
        # combined by that writer and retain their existing auxiliary spelling.
        x_frac = (
            split_coord_toward_zero(pin.location.x * 100_000 + pin.location.x_frac)[1]
            if pin.location.x_frac != 0
            else (pin.location_x_frac or 0)
        )
        y_frac = (
            split_coord_toward_zero(pin.location.y * 100_000 + pin.location.y_frac)[1]
            if pin.location.y_frac != 0
            else (pin.location_y_frac or 0)
        )
        _, length_frac = split_coord_toward_zero(
            pin.length * 100_000 + (pin.pin_length_frac or 0)
        )
        if x_frac != 0 or y_frac != 0 or length_frac != 0:
            payload = struct.pack("<iii", x_frac, y_frac, length_frac)
            entries.append((str(pin_idx), payload))

    if not entries:
        return None
    return encode_auxiliary_stream("PinFrac", entries)


def _resolve_pintext_context(
    pin: "AltiumSchPin",
    pin_index: int,
    *,
    resolve_name_font_id: Callable[["PinTextSettings"], int],
    resolve_designator_font_id: Callable[["PinTextSettings"], int],
) -> _PinTextContext:
    name_settings = pin.name_settings
    designator_settings = pin.designator_settings

    name_color = (
        name_settings.color
        if name_settings.font_mode == PinItemMode.CUSTOM
        else pin.color
    )
    designator_color = (
        designator_settings.color
        if designator_settings.font_mode == PinItemMode.CUSTOM
        else pin.color
    )
    name_needs_position = name_settings.position_mode == PinItemMode.CUSTOM
    des_needs_position = designator_settings.position_mode == PinItemMode.CUSTOM
    name_margin_mils = pin.name_margin_mils
    if name_margin_mils is None:
        name_margin_mils = 0.0 if name_needs_position else 50.0
    des_margin_mils = pin.designator_margin_mils
    if des_margin_mils is None:
        des_margin_mils = 0.0 if des_needs_position else 50.0

    return {
        "pintextdata_designator": str(pin_index),
        "name_font_id": resolve_name_font_id(name_settings),
        "designator_font_id": resolve_designator_font_id(designator_settings),
        "name_color": int(name_color),
        "designator_color": int(designator_color),
        "name_rotation": int(name_settings.rotation.value) * 90,
        "designator_rotation": int(designator_settings.rotation.value) * 90,
        "name_ref_to_comp": name_settings.rotation_anchor == PinTextAnchor.COMPONENT,
        "des_ref_to_comp": (
            designator_settings.rotation_anchor == PinTextAnchor.COMPONENT
        ),
        "name_needs_position": name_needs_position,
        "des_needs_position": des_needs_position,
        "name_margin_mils": float(name_margin_mils),
        "des_margin_mils": float(des_margin_mils),
        "name_has_custom_font": name_settings.font_mode == PinItemMode.CUSTOM,
        "des_has_custom_font": designator_settings.font_mode == PinItemMode.CUSTOM,
    }


def _build_pintext_attrs(ctx: _PinTextContext) -> bytes:
    name_position = None
    if ctx["name_needs_position"]:
        name_position = PinTextPosition(
            margin_mils=ctx["name_margin_mils"],
            orientation=PinTextOrientation(ctx["name_rotation"]),
            reference_to_component=ctx["name_ref_to_comp"],
        )
    designator_position = None
    if ctx["des_needs_position"]:
        designator_position = PinTextPosition(
            margin_mils=ctx["des_margin_mils"],
            orientation=PinTextOrientation(ctx["designator_rotation"]),
            reference_to_component=ctx["des_ref_to_comp"],
        )
    pin_text_data = PinTextData(
        format_type="AUTO",
        raw_data=bytearray(),
        name_font_id=ctx["name_font_id"] if ctx["name_has_custom_font"] else None,
        name_color=ctx["name_color"] if ctx["name_has_custom_font"] else None,
        designator_font_id=(
            ctx["designator_font_id"] if ctx["des_has_custom_font"] else None
        ),
        designator_color=(
            ctx["designator_color"] if ctx["des_has_custom_font"] else None
        ),
        position=name_position,
        name_position=name_position,
        designator_position=designator_position,
    )
    return pin_text_data.serialize()


# SchLib pin records are binary and hold ANSI text cut to 254 characters
# (Altium's dynamic-string writer in binary mode). Altium keeps
# the full text of a pin field that needs it in the PinWideText stream as a
# UTF-16 parameter string (Altium's pin wide-text writer), the
# tail of a long description in PinDesc as ASCII (AddPinLongDescriptionData),
# and the pair swap id, which the binary record has no field for, in
# PinMiscData (AddPinMiscDataData). Each entry is named by the pin's decimal
# index in the symbol's pin list.
PIN_WIDE_TEXT_FIELDS: tuple[tuple[str, str], ...] = (
    ("Desc", "description"),
    ("Name", "name"),
    ("Desig", "designator"),
    ("SwapId", "swap_id_pin"),
    ("SwapIDPart", "swap_id_part_and_pin"),
    ("DefValue", "default_value"),
)
PIN_BINARY_TEXT_UNITS = 254
PIN_TEXT_STREAMS = ("PinDesc", "PinMiscData", "PinWideText")


def _utf16_units(value: str) -> int:
    # codec: UTF-16 code-unit count (Altium's string lengths)
    return len(value.encode("utf-16-le")) // 2


def pin_text_needs_wide_entry(value: str) -> bool:
    """Whether Altium saves the pin text parameter."""
    if not value:
        return False
    return _utf16_units(value) >= PIN_BINARY_TEXT_UNITS or any(
        ord(character) > 0x7E and character != "\x8e" for character in value
    )


def _parameter_text(name: str, value: str) -> str:
    """Altium's parameter store with its parameter escape."""
    escaped = value.replace("\x8e", "\x8e\x8e").replace("|", "\xa6")
    return f"|{name.upper()}={escaped}"


def pin_parameter_value(parameters: str, name: str, *, mbcs: bool) -> str | None:
    """Altium's parameter lookup: the first entry named ``name``, any case."""
    from .altium_serializer import process_mbcs_string

    prefix = f"{name.upper()}="
    for entry in parameters.split("|"):
        if entry[: len(prefix)].upper() == prefix:
            value = entry[len(prefix) :]
            return process_mbcs_string(value) if mbcs else value.replace("\x8e", "|")
    return None


def _data_object_text(value: str, *, wide: bool) -> bytes:
    """A string as Altium writes it into a data object."""
    # codec: PinWideText and PinMiscData are UTF-16LE, PinDesc is ASCII
    encoded = value.encode("utf-16-le") if wide else value.encode("ascii", "replace")
    return len(encoded).to_bytes(4, "little") + encoded


def data_object_text(data: bytes, *, wide: bool) -> str:
    """
    A string as Altium reads it from a data object.

    The byte count is a signed 32-bit value read into a new array of that
    size, so bytes past the entry read as zero and a negative count fails
    (.NET cannot allocate the array).
    """
    if not data:
        return ""
    count = int.from_bytes(data[:4].ljust(4, bytes(1)), "little", signed=True)
    if count < 0:
        raise SchAuxiliaryStreamError("malformed", 0, "pin text byte count is negative")
    raw = data[4 : 4 + count].ljust(count, bytes(1))
    if not wide:
        # .NET Encoding.ASCII reads every byte above 0x7F as '?'.
        return "".join(chr(byte) if byte < 0x80 else "?" for byte in raw)
    # codec: PinWideText and PinMiscData are UTF-16LE
    return raw.decode("utf-16-le", "replace")


def _keeps_wide_text_field(pin: "AltiumSchPin", attribute: str, value: str) -> bool:
    """
    Whether the pin's PinWideText entry carries this field.

    Altium writes the fields NeedToSaveParameter selects. A field read from a
    stored entry also stays while it is unchanged: the binary string keeps its
    stored bytes, and without the entry a stored byte such as A6 (read
    through the entry as a pipe) would read back as U+00A6.
    """
    return (
        pin_text_needs_wide_entry(value) or pin._wide_text_read.get(attribute) == value
    )


def _pin_wide_text_entry(pin: "AltiumSchPin") -> str:
    return "".join(
        _parameter_text(field, value)
        for field, attribute in PIN_WIDE_TEXT_FIELDS
        if _keeps_wide_text_field(
            pin, attribute, value := str(getattr(pin, attribute, "") or "")
        )
    )


def pin_text_stream_entries(
    pins: Sequence["AltiumSchPin"],
) -> dict[str, list[tuple[str, bytes]]]:
    """The PinDesc, PinMiscData, and PinWideText entries Altium writes for pins."""
    entries: dict[str, list[tuple[str, bytes]]] = {
        name: [] for name in PIN_TEXT_STREAMS
    }
    for index, pin in enumerate(pins):
        description = str(pin.description or "")
        if _utf16_units(description) > PIN_BINARY_TEXT_UNITS:
            tail = description[PIN_BINARY_TEXT_UNITS:]
            entries["PinDesc"].append((str(index), _data_object_text(tail, wide=False)))
        pair = str(getattr(pin, "swap_id_pair", "") or "")
        if pair:
            parameters = _parameter_text("PairSwapID", pair)
            entries["PinMiscData"].append(
                (str(index), _data_object_text(parameters, wide=True))
            )
        wide = _pin_wide_text_entry(pin)
        if wide:
            entries["PinWideText"].append(
                (str(index), _data_object_text(wide, wide=True))
            )
    return entries


def encode_pin_text_stream(
    name: str,
    entries: list[tuple[str, bytes]],
    original: bytes | None,
) -> bytes | None:
    """
    Encode one pin text stream, or return None when Altium writes none.

    A stored stream that holds the same entries is returned as stored, and
    each unchanged entry keeps its stored compressed bytes.
    """
    stored = _stored_entries(name, original)
    if stored is not None and [(e.name, e.data) for e in stored] == entries:
        return original
    if not entries:
        return None
    raw = {entry.name: entry.compressed_data for entry in stored or ()}
    return encode_auxiliary_stream(name, entries, raw_compressed=raw)


def _stored_entries(
    name: str, original: bytes | None
) -> tuple[SchAuxiliaryEntry, ...] | None:
    if original is None:
        return None
    try:
        return _decode_managed_auxiliary_stream(original, expected_header=name).entries
    except SchAuxiliaryStreamError:
        return None


def apply_pin_text_entry(pin: "AltiumSchPin", stream: str, data: bytes) -> None:
    """Apply one PinDesc, PinMiscData, or PinWideText entry to its pin."""
    if stream == "PinDesc":
        pin.description = str(pin.description or "") + data_object_text(
            data, wide=False
        )
        return
    text = data_object_text(data, wide=True)
    if stream == "PinMiscData":
        pair = pin_parameter_value(text, "PairSwapID", mbcs=False)
        if pair is not None:
            pin.swap_id_pair = pair
        return
    for field, attribute in PIN_WIDE_TEXT_FIELDS:
        value = pin_parameter_value(text, field, mbcs=True)
        if value is not None:
            setattr(pin, attribute, value)
            pin._wide_text_read[attribute] = value


# The pin streams Altium's pins extended data reader
# reads after PinWideText, each entry a UTF-16 parameter string
# (ReadStringFromDataObject with Encoding.Unicode).
PIN_PARAMETER_STREAMS = (
    "PinSymbolLineWidth",
    "PinPackageLength",
    "PinPropagationDelay",
    "PinFunctionData",
)
_PIN_FUNCTION_LISTS = (
    ("PinSelectedFunctionsCount", "PinSelectedFunction", "selected_functions"),
    ("PinDefinedFunctionsCount", "PinDefinedFunction", "defined_functions"),
)
_EXPONENT_NUMBER = re.compile(
    r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", re.ASCII
)
_NON_FINITE_SYMBOLS = {
    "infinity": math.inf,
    "+infinity": math.inf,
    "-infinity": -math.inf,
    "nan": math.nan,
    "+nan": math.nan,
    "-nan": math.nan,
}


def apply_pin_extended_entry(pin: "AltiumSchPin", stream: str, data: bytes) -> None:
    """Apply one PinFrac or PIN_PARAMETER_STREAMS entry to its pin."""
    if stream == "PinFrac":
        _apply_pin_fraction(pin, data)
        return
    text = data_object_text(data, wide=True)
    if stream == "PinSymbolLineWidth":
        _apply_symbol_line_width(pin, text)
    elif stream == "PinPackageLength":
        value = pin_parameter_value(text, "PinPackageLength", mbcs=False)
        if value is not None:
            # UpdatePinPackageLengths: int.TryParse, else 0.
            pin.pin_package_length = _try_parse_managed_i32(value) or 0
    elif stream == "PinPropagationDelay":
        value = pin_parameter_value(text, "PinPropagationDelay", mbcs=False)
        if value is not None:
            # The pin propagation delay update: Altium's exponent number parse, else
            # 0.0.
            delay = try_parse_exponent(value)
            pin.propagation_delay = 0.0 if delay is None else delay
    elif stream == "PinFunctionData":
        _apply_pin_functions(pin, text)


def _apply_pin_fraction(pin: "AltiumSchPin", data: bytes) -> None:
    """
    Altium's pins fractional coords update: the fractional parts read
    reads three int32 values (missing bytes read as zero) and adds them to
    the pin's location and length.
    """
    x_part, y_part, length_part = struct.unpack("<iii", data[:12].ljust(12, bytes(1)))
    location = pin.location
    if x_part or y_part:
        x_whole, x_frac = split_coord_toward_zero(
            location.x * 100_000 + location.x_frac + x_part
        )
        y_whole, y_frac = split_coord_toward_zero(
            location.y * 100_000 + location.y_frac + y_part
        )
        pin.location = CoordPoint(x_whole, y_whole, x_frac, y_frac)
        pin.location_x_frac = x_frac
        pin.location_y_frac = y_frac
    if length_part:
        length_whole, length_frac = split_coord_toward_zero(
            pin.length * 100_000 + (pin.pin_length_frac or 0) + length_part
        )
        pin.length = length_whole
        pin.pin_length_frac = length_frac
        pin._length_mils = length_whole * 10 + length_frac / 10_000.0


def _apply_symbol_line_width(pin: "AltiumSchPin", text: str) -> None:
    """
    The pin's symbol line width: an integer parse cast to the size enum, else
    zero size.
    A value outside Monkey's enum keeps its number.
    """
    value = pin_parameter_value(text, "SymBol_LineWidth", mbcs=False)
    if value is None:
        return
    width = _try_parse_managed_i32(value) or 0
    known = {member.value for member in SymbolLineWidth}
    pin.symbol_line_width = (
        SymbolLineWidth(width) if width in known else cast(SymbolLineWidth, width)
    )


def _apply_pin_functions(pin: "AltiumSchPin", text: str) -> None:
    """
    UpdatePinFunctionData: when the count is present, read that many
    functions (int.TryParse, else 0), each missing one as empty text, and
    add them to the pin's lists.
    """
    for count_field, item_field, attribute in _PIN_FUNCTION_LISTS:
        count_text = pin_parameter_value(text, count_field, mbcs=False)
        if count_text is None:
            continue
        count = _try_parse_managed_i32(count_text) or 0
        functions: list[str] = getattr(pin, attribute)
        for index in range(1, count + 1):
            value = pin_parameter_value(text, f"{item_field}{index}", mbcs=False)
            functions.append("" if value is None else value)


def try_parse_exponent(text: str) -> float | None:
    """
    Altium's exponent number parse: double.TryParse with AllowLeadingSign,
    AllowDecimalPoint and AllowExponent and a '.' separator. Trailing NULs
    are allowed, an overflow reads as an infinity, and the infinity and NaN
    symbols are matched ignoring case.
    """
    number = text.rstrip("\x00")
    if _EXPONENT_NUMBER.fullmatch(number):
        return float(number)
    return _NON_FINITE_SYMBOLS.get(text.strip().casefold())


# The order Altium's pins extended data reader reads a
# component's pin streams in.
PIN_STREAM_ORDER = (
    "PinFrac",
    "PinDesc",
    "PinMiscData",
    "PinTextData",
    "PinWideText",
    *PIN_PARAMETER_STREAMS,
    "PinVerticalMarginData",
)
# The pin streams Altium writes from pin values (Altium's exporter library V5
# AddPinFractionalPartsData, AddPinSymbolLineWidthData, AddPinPackageLengthData,
# AddPinPropagationData, AddPinFunctionData).
PIN_VALUE_STREAMS = ("PinFrac", *PIN_PARAMETER_STREAMS)


def pins_hold_stream_values(pins: Sequence["AltiumSchPin"], stream: str) -> bool:
    """Whether every pin still holds the values it read from ``stream``."""
    return all(_pin_holds_stream_values(pin, stream) for pin in pins)


def _pin_holds_stream_values(pin: "AltiumSchPin", stream: str) -> bool:
    if stream == "PinFrac":
        location = pin.location
        stored = pin._source_location
        return (location.x, location.y, location.x_frac, location.y_frac) == (
            stored.x,
            stored.y,
            stored.x_frac,
            stored.y_frac,
        ) and pin._length_mils == pin._source_length_mils
    if stream == "PinSymbolLineWidth":
        return int(pin.symbol_line_width) == int(pin._source_symbol_line_width)
    if stream == "PinPackageLength":
        return pin.pin_package_length == pin._source_pin_package_length
    if stream == "PinPropagationDelay":
        delay, stored_delay = pin.propagation_delay, pin._source_propagation_delay
        return delay == stored_delay or (math.isnan(delay) and math.isnan(stored_delay))
    return (
        pin.selected_functions == pin._source_selected_functions
        and pin.defined_functions == pin._source_defined_functions
    )


def pin_value_stream_entries(
    pins: Sequence["AltiumSchPin"], stream: str
) -> list[tuple[str, bytes]]:
    """
    The entries Altium's exporter library V5 writes to ``stream``: one per pin
    whose value is not the default, named by the pin's index.
    """
    entries: list[tuple[str, bytes]] = []
    for index, pin in enumerate(pins):
        if stream == "PinFrac":
            data = _pin_fraction_entry(pin)
        else:
            text = _pin_parameter_entry_text(pin, stream)
            data = _data_object_text(text, wide=True) if text else None
        if data is not None:
            entries.append((str(index), data))
    return entries


def _pin_fraction_entry(pin: "AltiumSchPin") -> bytes | None:
    """AddPinFractionalPartsData, with PinFitsOnUnit_DXP2004SP1's split."""
    location = pin.location
    x_frac = split_coord_toward_zero(location.x * 100_000 + location.x_frac)[1]
    y_frac = split_coord_toward_zero(location.y * 100_000 + location.y_frac)[1]
    length = pin.length * 100_000 + (pin.pin_length_frac or 0)
    length_frac = split_coord_toward_zero(length)[1]
    if not (x_frac or y_frac or length_frac):
        return None
    return struct.pack("<iii", x_frac, y_frac, length_frac)


def _pin_parameter_entry_text(pin: "AltiumSchPin", stream: str) -> str:
    if stream == "PinSymbolLineWidth":
        width = int(pin.symbol_line_width)
        return _parameter_text("SymBol_LineWidth", str(width)) if width else ""
    if stream == "PinPackageLength":
        length = pin.pin_package_length
        return _parameter_text("PinPackageLength", str(length)) if length else ""
    if stream == "PinPropagationDelay":
        delay = pin.propagation_delay
        return (
            _parameter_text("PinPropagationDelay", delay_to_string(delay))
            if delay != 0.0
            else ""
        )
    return "".join(
        _pin_function_text(functions, count_field, item_field)
        for count_field, item_field, functions in (
            (
                "PinSelectedFunctionsCount",
                "PinSelectedFunction",
                pin.selected_functions,
            ),
            ("PinDefinedFunctionsCount", "PinDefinedFunction", pin.defined_functions),
        )
    )


def _pin_function_text(functions: list[str], count_field: str, item_field: str) -> str:
    if not functions:
        return ""
    return _parameter_text(count_field, str(len(functions))) + "".join(
        _parameter_text(f"{item_field}{index}", function)
        for index, function in enumerate(functions, start=1)
    )


def delay_to_string(value: float) -> str:
    """
    Altium's delay formatter: the .NET "E" format (six decimals, a signed
    three-digit exponent) with the invariant infinity and NaN symbols.
    """
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    mantissa, exponent = f"{value:.6E}".split("E", maxsplit=1)
    return f"{mantissa}E{int(exponent):+04d}"
