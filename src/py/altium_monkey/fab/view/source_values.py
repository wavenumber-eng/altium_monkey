"""Saved values outside their native domain, which the readers read as
Altium's default.

The Fab view warns ``source_value_defaulted`` once for each record that holds
one, naming the field and the value saved, as Rust's document reader does
(``Pad::decode``, ``attach_exact_corners``, ``ComponentBody::decode``):

- a Pad: a SubRecord 6 lane corner above 100% or alternate shape outside
  the pad shape codes (0 to 10), on the lanes its stack mode reads; a stack
  mode outside Simple, Top-Middle-Bottom and Full Stack; a SubRecord 6 hole
  shape outside Round, Square and Slot; a full-stack table whose rows do not
  fill its block; relief entries above 255. The first such field is named.
- a Pad's CornerRadiusChamfer entry whose LAYER does not read, or that
  saves neither a finite CRPCTEX nor a readable CRSIZE;
- a ComponentBody key whose value does not read (its lengths, angles,
  opacity, colour, checksum, integers and flags).

An omitted key or a short record reads its defaults and is no fault.
"""

from __future__ import annotations

import math
import re
import struct
from collections.abc import Callable, Mapping

from altium_monkey.altium_pcb_layer_ref import PcbLayerRef

# SubRecord 6 offsets (the Pads6 record notes, "SubRecord 6").
_HOLE_SHAPE = 262
_ALTERNATE_SHAPES = 532
_CORNER_PERCENT = 564
_TABLE_COUNT = 628
_TABLE_STRIDE = 632
_TABLE_START = 636
_GEOMETRY_LENGTH = 596
_LANES = 32
_BOTTOM_LANE = 31
# Native defaults where a SubRecord 6 ends early: alternate shape Rounded (1),
# corner 0, hole shape Round (0).
_DEFAULT_ALTERNATE = 1
_MAX_CORNER_PERCENT = 100
_MAX_TSHAPE = 10
_HOLE_SHAPES = frozenset({0, 1, 2})
_STACK_MODES = frozenset({0, 1, 2})
_MAX_RELIEF_ENTRIES = 255
_LEGACY_TOP = 1
_LEGACY_BOTTOM = 32

_FLOAT = re.compile(
    r"[+-]?(?:inf|infinity|nan|(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)", re.IGNORECASE
)
_SCR_KEY = re.compile(r"SCR(\d+)\.(LAYER|CRPCTEX|CRSIZE)", re.IGNORECASE)


def _token(value: object) -> str:
    """A property value as Altium's reader takes it: blanks and NULs off."""

    return str(value).strip().strip("\x00").strip()


def _float(text: str) -> float | None:
    """A decimal number as Rust's ``f64`` reads it, infinities and NaN too."""

    if not _FLOAT.fullmatch(text):
        return None
    return float(text)


def _delphi_integer(text: str) -> int | None:
    """An integer as Altium reads it: a sign, then decimal digits or ``$``
    or ``0x`` hexadecimal; anything else (``1.0``) does not read."""

    negative = text[:1] == "-"
    digits = text[1:] if text[:1] in {"-", "+"} else text
    radix = 10
    if digits[:1] == "$":
        radix, digits = 16, digits[1:]
    elif digits[:2] in {"0x", "0X"}:
        radix, digits = 16, digits[2:]
    allowed = "0123456789abcdefABCDEF" if radix == 16 else "0123456789"
    if not digits or any(character not in allowed for character in digits):
        return None
    magnitude = int(digits, radix)
    if magnitude > 2**63 - 1:
        return None
    return -magnitude if negative else magnitude


def _mils(text: str) -> float | None:
    """A length, ``<n>mil`` or internal units, finite."""

    numeric, scale = (
        (text[:-3].strip(), 10000.0) if text[-3:].lower() == "mil" else (text, 1.0)
    )
    value = _float(numeric)
    if value is None or not math.isfinite(value * scale):
        return None
    return value * scale


def _u32(text: str) -> int | None:
    value = _delphi_integer(text)
    return value if value is not None and 0 <= value <= 0xFFFFFFFF else None


def _checksum(text: str) -> int | None:
    if _u32(text) is not None:
        return 0
    value = _delphi_integer(text)
    return value if value is not None and -(2**31) <= value < 2**31 else None


def _flag(text: str) -> bool | None:
    if text.upper() == "TRUE" or text == "T":
        return True
    if text.upper() == "FALSE" or text == "F":
        return False
    return None


# A component body's keys in the order Rust's reader reads them, each with
# the parser whose failure is a fault. Text keys always read.
_BODY_KEYS: tuple[tuple[str, Callable[[str], object | None]], ...] = (
    ("STANDOFFHEIGHT", _mils),
    ("OVERALLHEIGHT", _mils),
    ("CAVITYHEIGHT", _mils),
    ("MODEL.2D.X", _mils),
    ("MODEL.2D.Y", _mils),
    ("MODEL.3D.DZ", _mils),
    ("MODEL.2D.ROTATION", _float),
    ("MODEL.3D.ROTX", _float),
    ("MODEL.3D.ROTY", _float),
    ("MODEL.3D.ROTZ", _float),
    ("MODEL.EXTRUDED.MINZ", _mils),
    ("MODEL.EXTRUDED.MAXZ", _mils),
    ("MODEL.CYLINDER.RADIUS", _mils),
    ("MODEL.CYLINDER.HEIGHT", _mils),
    ("MODEL.SPHERE.RADIUS", _mils),
    ("BODYOPACITY3D", _float),
    ("BODYCOLOR3D", _u32),
    ("MODEL.CHECKSUM", _checksum),
    ("KIND", _delphi_integer),
    ("UNIONINDEX", _delphi_integer),
    ("SUBPOLYINDEX", _delphi_integer),
    ("BODYPROJECTION", _delphi_integer),
    ("MODEL.MODELTYPE", _delphi_integer),
    ("ISBOARDCUTOUT", _flag),
    ("ISSHAPEBASED", _flag),
    ("MODEL.EMBED", _flag),
    ("BODYOVERRIDECOLOR", _flag),
)


def _property(properties: Mapping[str, object], key: str) -> str | None:
    """The first value saved for ``key``, its case ignored, or None."""

    if key in properties:
        return _token(properties[key])
    for name, value in properties.items():
        if str(name).strip().upper() == key:
            return _token(value)
    return None


def body_value_fault(body: object) -> str | None:
    """The fault of a component body's saved keys, or None."""

    properties = getattr(body, "properties", None) or {}
    bad = [
        key
        for key, parse in _BODY_KEYS
        if (value := _property(properties, key)) is not None and parse(value) is None
    ]
    return f"ComponentBody {', '.join(bad)}" if bad else None


def _stack_lanes(mode: int, layer: int) -> tuple[int, ...]:
    """The SubRecord 6 lanes a pad's stack mode reads, in reading order."""

    if mode == 1:
        return (0, 1, _BOTTOM_LANE)
    if mode == 2:
        return tuple(range(_LANES))
    if layer == _LEGACY_BOTTOM:
        return (_BOTTOM_LANE,)
    return (layer - 1,) if _LEGACY_TOP <= layer < _LEGACY_BOTTOM else (0,)


def _lane_fault(geometry: bytes, lane: int) -> str | None:
    corner = geometry[_CORNER_PERCENT + lane]
    if corner > _MAX_CORNER_PERCENT:
        return f"SubRecord 6 lane {lane} corner {corner}%, above {_MAX_CORNER_PERCENT}%"
    alternate = geometry[_ALTERNATE_SHAPES + lane]
    if alternate > _MAX_TSHAPE:
        return f"SubRecord 6 lane {lane} alternate shape {alternate}"
    return None


def _geometry(by_layer: bytes) -> bytes:
    """SubRecord 6 over its native defaults where it ends early."""

    template = bytearray(_GEOMETRY_LENGTH)
    template[_ALTERNATE_SHAPES : _ALTERNATE_SHAPES + _LANES] = bytes(
        [_DEFAULT_ALTERNATE] * _LANES
    )
    present = min(len(by_layer), _GEOMETRY_LENGTH)
    template[:present] = by_layer[:present]
    return bytes(template)


def _table_fault(by_layer: bytes) -> str | None:
    if len(by_layer) <= _TABLE_START:
        return None
    count, stride = struct.unpack_from("<ii", by_layer, _TABLE_COUNT)
    if count < 1:
        return None
    if stride >= 0 and count * stride + _TABLE_START == len(by_layer):
        return None
    return (
        f"full-stack table of {count} rows of {stride} bytes, which do not fill "
        f"its {len(by_layer) - _TABLE_START} bytes"
    )


def pad_value_fault(pad: object) -> str | None:
    """The first field of a pad's saved record outside its native domain, or None."""

    by_layer = bytes(getattr(pad, "_subrecord6_data", b"") or b"")
    geometry = _geometry(by_layer) if by_layer else None
    mode = int(getattr(pad, "pad_mode", 0) or 0)
    stack: str | None = None
    if mode not in _STACK_MODES:
        stack = f"stack mode {mode}"
    elif geometry is not None:
        layer = int(getattr(pad, "layer", _LEGACY_TOP) or 0)
        for lane in _stack_lanes(mode, layer):
            stack = _lane_fault(geometry, lane)
            if stack is not None:
                break
    if stack is not None:
        return stack
    if int(getattr(pad, "hole_size", 0) or 0) != 0 and geometry is not None:
        shape = geometry[_HOLE_SHAPE]
        if shape not in _HOLE_SHAPES:
            return f"SubRecord 6 hole shape {shape}"
    table = _table_fault(by_layer)
    if table is not None:
        return table
    relief = int(getattr(pad, "cache_relief_entries", 0) or 0)
    if relief > _MAX_RELIEF_ENTRIES:
        return f"relief entries {relief}, above {_MAX_RELIEF_ENTRIES}"
    return None


def _corner_size(text: str) -> int | None:
    value = _float(text)
    if value is None or not math.isfinite(value):
        return None
    whole = math.trunc(value)
    return whole if 0 <= whole <= 0xFFFFFFFF else None


def corner_entry_fault(record: object) -> str | None:
    """The first CornerRadiusChamfer entry of a record that does not read:
    its LAYER does not name a layer, or it saves neither a finite CRPCTEX
    nor a readable CRSIZE (an absolute radius, read and drawn by neither
    view)."""

    entries: dict[int, dict[str, str]] = {}
    for key, value in (getattr(record, "properties", None) or {}).items():
        match = _SCR_KEY.fullmatch(str(key).strip())
        if match is not None:
            entries.setdefault(int(match.group(1)), {}).setdefault(
                match.group(2).upper(), _token(value)
            )
    index = 0
    while index in entries:
        entry = entries[index]
        layer, percent, size = (
            entry.get("LAYER", ""),
            entry.get("CRPCTEX", ""),
            entry.get("CRSIZE", ""),
        )
        try:
            layer_read = PcbLayerRef.parse(layer.strip()) is not None
        except (TypeError, ValueError):
            layer_read = False
        percent_value = _float(percent)
        percent_read = percent_value is not None and math.isfinite(percent_value)
        if not (layer_read and (percent_read or _corner_size(size) is not None)):
            return (
                f"CornerRadiusChamfer entry {index} (LAYER {layer!r}, "
                f"CRPCTEX {percent!r}, CRSIZE {size!r})"
            )
        index += 1
    return None


def defaulted_message(fault: str) -> str:
    """The warning's line, as Rust's reader words it."""

    return f"{fault} is outside its native domain; its default was used"
