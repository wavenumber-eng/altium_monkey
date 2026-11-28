"""Shared enum definitions used across schematic and PCB workflows."""

from enum import IntEnum
from typing import TypeVar

_EnumT = TypeVar("_EnumT", bound=IntEnum)


def _byte_enum_or_raw_int(
    enum_type: type[_EnumT], value: int, field_name: str
) -> _EnumT | int:
    """Return a named byte enum member or retain an unnamed byte value."""
    if not 0 <= value <= 255:
        raise ValueError(f"{field_name} must be between 0 and 255, got {value}")
    try:
        return enum_type(value)
    except ValueError:
        return value


def _named_byte_enum_value(
    enum_type: type[_EnumT], value: _EnumT | int, field_name: str
) -> int:
    """Return a named enum's byte value for authored serialization."""
    try:
        return int(enum_type(value))
    except (TypeError, ValueError):
        raise ValueError(
            f"{field_name} must be a named {enum_type.__name__} value, got {value!r}"
        ) from None


class ComponentKind(IntEnum):
    """Component kind classification used by BOM and netlist helpers."""

    STANDARD = 0
    MECHANICAL = 1
    GRAPHICAL = 2
    NET_TIE_BOM = 3
    NET_TIE_NO_BOM = 4
    STANDARD_NO_BOM = 5
    JUMPER = 6


COMPONENT_KIND_NAMES = {
    ComponentKind.STANDARD: "Standard",
    ComponentKind.MECHANICAL: "Mechanical",
    ComponentKind.GRAPHICAL: "Graphical",
    ComponentKind.NET_TIE_BOM: "Net Tie (BOM)",
    ComponentKind.NET_TIE_NO_BOM: "Net Tie (No BOM)",
    ComponentKind.STANDARD_NO_BOM: "Standard (No BOM)",
    ComponentKind.JUMPER: "Jumper",
}
