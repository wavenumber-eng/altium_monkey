"""Component-kind parsing and policy helpers."""

from __future__ import annotations

from .altium_serializer import try_parse_dotnet_integer
from .altium_common_enums import ComponentKind, _byte_enum_or_raw_int


def _read_kind(value: object) -> int:
    parsed = try_parse_dotnet_integer(value, -(1 << 31), (1 << 31) - 1)
    return 0 if parsed is None else parsed


def parse_component_kind(record: dict[str, str]) -> ComponentKind | int:
    """Parse component kind from the versioned record fields."""
    # Altium's file format reader reads each through Altium's byte import (the byte
    # read): text int.TryParse rejects reads 0, and Convert.ToByte refuses only an
    # integer outside a byte.
    v1 = _read_kind(record.get("COMPONENTKIND", record.get("ComponentKind", 0)))
    v2 = _read_kind(
        record.get("COMPONENTKINDVERSION2", record.get("ComponentKindVersion2", 0))
    )
    v3 = _read_kind(
        record.get("COMPONENTKINDVERSION3", record.get("ComponentKindVersion3", 0))
    )
    parsed_v1 = _byte_enum_or_raw_int(ComponentKind, v1, "ComponentKind")
    parsed_v2 = _byte_enum_or_raw_int(ComponentKind, v2, "ComponentKindVersion2")
    parsed_v3 = _byte_enum_or_raw_int(ComponentKind, v3, "ComponentKindVersion3")

    if v3 == 6:
        return parsed_v3
    if v2 >= 5:
        return parsed_v2
    return parsed_v1


def component_kind_includes_in_netlist(kind: ComponentKind | int) -> bool:
    """Return whether this component kind participates in netlist generation."""
    return kind != ComponentKind.GRAPHICAL


def component_kind_includes_in_bom(kind: ComponentKind | int) -> bool:
    """Return whether this component kind participates in BOM generation."""
    return kind not in (
        ComponentKind.GRAPHICAL,
        ComponentKind.NET_TIE_NO_BOM,
        ComponentKind.STANDARD_NO_BOM,
    )
