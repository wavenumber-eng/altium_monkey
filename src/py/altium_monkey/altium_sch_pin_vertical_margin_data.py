"""Decode and encode the private SchLib pin vertical-margin stream."""

from __future__ import annotations

import struct
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from .altium_sch_auxiliary_codec import (
    SchAuxiliaryEntry,
    _decode_managed_auxiliary_stream,
    _error,
    _try_parse_managed_i32,
    encode_auxiliary_stream,
)
from .altium_sch_enums import PinItemMode
from ._sch_managed_numeric import split_coord_toward_zero as _split_coord_toward_zero

if TYPE_CHECKING:
    from .altium_record_sch__pin import AltiumSchPin, PinTextSettings


_HEADER: Final = "PinVerticalMarginData"
_DESIGNATOR_KEY: Final = "PINDESIGNATORVERTICALMARGIN"
_NAME_KEY: Final = "PINNAMEVERTICALMARGIN"
_I32_MIN: Final = -(1 << 31)
_I32_MAX: Final = (1 << 31) - 1


@dataclass(frozen=True, slots=True)
class _PinVerticalMargins:
    designator: int | None = None
    name: int | None = None


@dataclass(frozen=True, slots=True)
class _PinVerticalMarginEntry:
    pin_index: int
    margins: _PinVerticalMargins
    payload: bytes
    compressed_data: bytes


def _decode_pin_vertical_margin_stream(
    data: bytes,
) -> tuple[_PinVerticalMarginEntry, ...]:
    """
    The entries Altium's pin vertical margin data update applies.

    Rows are read as Altium's pin extended data reader reads them (HEADER is not
    checked, Weight rows, only 0xD0 rows). An entry whose name is not a nonnegative pin
    index (int.TryParse) is skipped.
    """
    return _pin_vertical_margin_entries(
        _decode_managed_auxiliary_stream(data, expected_header=_HEADER).entries
    )


def _pin_vertical_margin_entries(
    decoded: Sequence[SchAuxiliaryEntry],
) -> tuple[_PinVerticalMarginEntry, ...]:
    """The margin entries of decoded rows whose name is a pin index."""
    entries: list[_PinVerticalMarginEntry] = []
    for entry in decoded:
        pin_index = _try_parse_managed_i32(entry.name)
        if pin_index is None or pin_index < 0:
            continue
        entries.append(
            _PinVerticalMarginEntry(
                pin_index=pin_index,
                margins=_decode_entry_payload(entry.data, entry.offset),
                payload=entry.data,
                compressed_data=entry.compressed_data,
            )
        )
    return tuple(entries)


def _decode_entry_payload(data: bytes, offset: int) -> _PinVerticalMargins:
    """
    Read an entry as Altium's pin vertical margin update does: Altium's data object
    string read (a signed byte count read into a new array, so bytes past the entry are
    zero and a negative count throws), then Altium's parameter lookup and int.TryParse
    for each margin; a value that does not parse is not applied.
    """
    if not data:
        return _PinVerticalMargins()
    byte_length = struct.unpack_from("<i", data.ljust(4, bytes(1)))[0]
    if byte_length < 0:
        raise _error("malformed", offset, "UTF-16 byte length is negative")
    raw = data[4 : 4 + byte_length].ljust(byte_length, bytes(1))
    # codec: pin extended data is UTF-16LE (WriteStringToDataObject, Encoding.Unicode)
    parameters = raw.decode("utf-16-le", "replace")
    return _PinVerticalMargins(
        designator=_parameter_margin(parameters, _DESIGNATOR_KEY),
        name=_parameter_margin(parameters, _NAME_KEY),
    )


def _parameter_margin(parameters: str, key: str) -> int | None:
    """Altium's parameter lookup (first ``KEY=`` entry, any case), then int.TryParse."""
    prefix = f"{key}=".upper()
    for field in parameters.split("|"):
        if field[: len(prefix)].upper() == prefix:
            return _try_parse_managed_i32(field[len(prefix) :])
    return None


def _encode_pin_vertical_margin_stream(
    pins: Sequence[AltiumSchPin],
    *,
    original_stream: bytes | None = None,
) -> bytes | None:
    original_entries = _raw_entries_by_name(original_stream)
    prepared: list[tuple[str, bytes]] = []
    raw_compressed: dict[str, bytes] = {}
    for pin_index, pin in enumerate(pins):
        margins = _margins_from_pin(pin)
        if margins.designator is None and margins.name is None:
            continue
        name = str(pin_index)
        original = original_entries.get(name)
        if original is not None and original.margins == margins:
            prepared.append((name, original.payload))
            raw_compressed[name] = original.compressed_data
        else:
            prepared.append((name, _encode_entry_payload(margins)))
    if not prepared:
        return None
    return encode_auxiliary_stream(
        _HEADER,
        prepared,
        raw_compressed=raw_compressed or None,
    )


def _raw_entries_by_name(
    original_stream: bytes | None,
) -> dict[str, _PinVerticalMarginEntry]:
    if original_stream is None:
        return {}
    entries = _decode_pin_vertical_margin_stream(original_stream)
    return {str(entry.pin_index): entry for entry in entries}


def _margins_from_pin(pin: AltiumSchPin) -> _PinVerticalMargins:
    return _PinVerticalMargins(
        designator=_margin_from_settings(pin.designator_settings),
        name=_margin_from_settings(pin.name_settings),
    )


def _margin_from_settings(settings: PinTextSettings) -> int | None:
    if settings.position_mode != PinItemMode.CUSTOM:
        return None
    whole = _checked_authored_part(
        settings.position_vertical_margin,
        "vertical-margin whole part",
    )
    fraction = _checked_authored_part(
        settings.position_vertical_margin_frac,
        "vertical-margin fractional part",
    )
    value = whole * 100_000 + fraction
    if not _I32_MIN <= value <= _I32_MAX:
        raise _error(
            "malformed", 0, "authored vertical-margin value exceeds signed i32"
        )
    return value


def _checked_authored_part(value: int | None, field: str) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int):
        raise _error("malformed", 0, f"authored {field} must be an integer")
    if not _I32_MIN <= value <= _I32_MAX:
        raise _error("malformed", 0, f"authored {field} exceeds signed i32")
    return value


def _encode_entry_payload(margins: _PinVerticalMargins) -> bytes:
    fields: list[str] = []
    if margins.designator is not None:
        fields.append(f"{_DESIGNATOR_KEY}={margins.designator}")
    if margins.name is not None:
        fields.append(f"{_NAME_KEY}={margins.name}")
    if not fields:
        raise _error("malformed", 0, "vertical-margin entry has no fields")
    # codec: pin extended data is UTF-16LE (WriteStringToDataObject, Encoding.Unicode)
    encoded = ("|" + "|".join(fields)).encode("utf-16-le")
    return struct.pack("<i", len(encoded)) + encoded


def _apply_pin_vertical_margins(
    pins: Sequence[AltiumSchPin],
    entries: Sequence[_PinVerticalMarginEntry],
) -> None:
    staged_names = [replace(pin.name_settings) for pin in pins]
    staged_designators = [replace(pin.designator_settings) for pin in pins]
    changed: set[int] = set()
    for entry in entries:
        if entry.pin_index >= len(pins):
            continue
        changed.add(entry.pin_index)
        if entry.margins.designator is not None:
            _apply_margin(
                staged_designators[entry.pin_index],
                entry.margins.designator,
            )
        if entry.margins.name is not None:
            _apply_margin(staged_names[entry.pin_index], entry.margins.name)
    for pin_index in changed:
        pins[pin_index].name_settings = staged_names[pin_index]
        pins[pin_index].designator_settings = staged_designators[pin_index]


def _apply_margin(settings: PinTextSettings, value: int) -> None:
    whole, fraction = _split_coord_toward_zero(value)
    settings.position_mode = PinItemMode.CUSTOM
    settings.position_vertical_margin = whole
    settings.position_vertical_margin_frac = fraction
