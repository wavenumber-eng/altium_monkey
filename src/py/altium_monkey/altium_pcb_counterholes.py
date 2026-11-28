"""Read-only decoding of a PcbDoc's pad counterholes.

Two sections hold them (the Counterholes record notes):

- ``CounterHolesSection/Data`` holds each counterhole's parameters under a
  key;
- the ``Data`` stream of the storage with an empty name maps a pad's index
  in ``Pads6`` to its counterhole keys, in order.

Decoding never stops: a malformed entry is left out and named in
``problems``, and the rest is kept.
"""

from __future__ import annotations

import json
import re
import struct
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Literal

COUNTERHOLES_STREAM = "CounterHolesSection/Data"
# Altium names the pad mapping section with an empty string, so its stream
# sits in a storage with an empty name.
PAD_COUNTERHOLES_STREAM = "/Data"

_UNITS_PER_MIL = Decimal(10000)
_UNITS_PER = {
    "mil": _UNITS_PER_MIL,
    "mm": _UNITS_PER_MIL * Decimal(1000) / Decimal("25.4"),
    "um": _UNITS_PER_MIL / Decimal("25.4"),
    "in": _UNITS_PER_MIL * Decimal(1000),
}
_LENGTH = re.compile(r"^\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*([A-Za-z]*)\s*$")

CounterholeSide = Literal["top", "bottom"]


@dataclass(frozen=True)
class PcbCounterholeParams:
    """One counterhole's parameters.

    ``side`` is the side it is drilled from (saved ``Dir`` 0, from top to
    bottom, is top). Lengths are Altium internal units (1/10000 mil);
    ``angle_degrees`` is 0 for a counterbore. ``material`` is the saved
    material: 0 none, 1 copper plated, 2 surface finish (the Counterholes
    record notes, "``CounterHolesSection/Data``: the parameters").
    """

    key: int
    side: CounterholeSide
    diameter_units: int
    depth_units: int
    angle_degrees: float
    material: int

    @property
    def countersink(self) -> bool:
        """A countersink has a cone angle; a counterbore has none."""
        return self.angle_degrees > 1e-9

    @property
    def plated(self) -> bool:
        """Copper plated or surface finished: anything but no material."""
        return self.material != 0


@dataclass(frozen=True)
class PcbCounterholeTable:
    """A board's counterhole parameters by key, and each pad's keys in order."""

    params: Mapping[int, PcbCounterholeParams] = field(default_factory=dict)
    pad_keys: Mapping[int, tuple[int, ...]] = field(default_factory=dict)
    problems: tuple[str, ...] = ()

    def pad_counterholes(self, pad_index: int) -> tuple[PcbCounterholeParams, ...]:
        """A pad's counterholes in its saved order; unknown keys are left out."""
        return tuple(
            self.params[key]
            for key in self.pad_keys.get(pad_index, ())
            if key in self.params
        )


def length_units(text: str) -> int | None:
    """A saved length such as ``42mil`` or ``1.0668mm`` in internal units."""

    match = _LENGTH.match(text)
    if match is None:
        return None
    unit = (match[2] or "mil").lower()
    scale = _UNITS_PER.get(unit)
    if scale is None:
        return None
    try:
        return int((Decimal(match[1]) * scale).to_integral_value())
    except (InvalidOperation, ValueError):
        return None


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.offset = 0

    def u32(self) -> int:
        value = struct.unpack_from("<I", self.data, self.offset)[0]
        self.offset += 4
        return int(value)

    def text(self) -> str:
        size = self.u32()
        if size > len(self.data) - self.offset:
            raise ValueError("a text runs past the end of the section")
        raw = self.data[self.offset : self.offset + size]
        self.offset += size
        return raw.decode("utf-16-le", "replace").split("\x00", 1)[0]


def _params(key: int, text: str) -> PcbCounterholeParams | str:
    try:
        data = json.loads(text)
    except ValueError:
        return f"counterhole {key}: its parameters are not JSON"
    if not isinstance(data, dict):
        return f"counterhole {key}: its parameters are not an object"
    diameter = length_units(str(data.get("Diam", "")))
    depth = length_units(str(data.get("Depth", "")))
    if diameter is None or depth is None or diameter <= 0:
        return f"counterhole {key}: its diameter or depth cannot be read"
    try:
        angle = float(data.get("Ang", 0) or 0)
        direction = int(data.get("Dir", 0) or 0)
        material = int(data.get("Mat", 1) if data.get("Mat") is not None else 1)
    except (TypeError, ValueError):
        return f"counterhole {key}: its angle, direction or material cannot be read"
    return PcbCounterholeParams(
        key,
        "bottom" if direction == 1 else "top",
        diameter,
        max(depth, 0),
        angle,
        material,
    )


def _read_params(data: bytes, problems: list[str]) -> dict[int, PcbCounterholeParams]:
    found: dict[int, PcbCounterholeParams] = {}
    reader = _Reader(data)
    try:
        if reader.u32() < 1:
            return found
        for _ in range(reader.u32()):
            text = reader.text()
            key = reader.u32()
            params = _params(key, text)
            if isinstance(params, str):
                problems.append(params)
            else:
                found[key] = params
    except (struct.error, ValueError) as error:
        problems.append(f"the counterhole section ends early: {error}")
    return found


def _read_pad_keys(data: bytes, problems: list[str]) -> dict[int, tuple[int, ...]]:
    found: dict[int, tuple[int, ...]] = {}
    reader = _Reader(data)
    try:
        if reader.u32() < 1:
            return found
        for _ in range(reader.u32()):
            pad = reader.u32()
            count = reader.u32()
            if count * 4 > len(data) - reader.offset:
                raise ValueError(f"pad {pad}'s keys run past the end")
            found[pad] = tuple(reader.u32() for _ in range(count))
    except (struct.error, ValueError) as error:
        problems.append(f"the pad counterhole section ends early: {error}")
    return found


def read_pcb_counterholes(streams: Mapping[str, bytes]) -> PcbCounterholeTable:
    """Decode the counterhole sections of a PcbDoc's streams (by path)."""

    params_data = streams.get(COUNTERHOLES_STREAM)
    mapping_data = streams.get(PAD_COUNTERHOLES_STREAM)
    if not params_data or not mapping_data:
        return PcbCounterholeTable()
    problems: list[str] = []
    params = _read_params(params_data, problems)
    pad_keys = _read_pad_keys(mapping_data, problems)
    for pad, keys in pad_keys.items():
        missing = [key for key in keys if key not in params]
        if missing:
            problems.append(f"pad {pad} names counterholes {missing} the section lacks")
    return PcbCounterholeTable(params, pad_keys, tuple(problems))


__all__ = (
    "COUNTERHOLES_STREAM",
    "PAD_COUNTERHOLES_STREAM",
    "PcbCounterholeParams",
    "PcbCounterholeTable",
    "length_units",
    "read_pcb_counterholes",
)
