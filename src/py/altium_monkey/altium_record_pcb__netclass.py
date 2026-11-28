"""
Altium PCB object class record.

Parse class definitions from `Classes6/Data`.

Despite the historical class name `AltiumPcbNetClass`, this stream stores
multiple PCB object-class families: net classes, component classes, pad
classes, layer classes, differential-pair classes, polygon classes, and
from-to classes.
"""

import logging
from dataclasses import dataclass, field
from typing import Any

from .altium_pcb_enums import PcbNetClassKind
from .altium_pcb_property_helpers import parse_pcb_int_token

log = logging.getLogger(__name__)


@dataclass
class AltiumPcbNetClass:
    """
    PCB object class definition from `Classes6/Data`.

    PCB object classes group objects (nets, components, pads, layers,
    differential pairs, polygons, etc.)
    together for design rule application and organization.

    Attributes:
        name: Class name (e.g., "All Nets", "Power Nets", "Signal Nets")
        kind: Class type (0=Net, 1=Component, 2=From-To, 3=Pad, 4=Layer, 6=Diff Pair,
            7=Polygon). Other stored values (Altium also names 5 and 8 to 12)
            are kept as the raw integer.
        member_count: Number of members in this class
        members: List of member names/IDs
        enabled: Is class enabled
        super_class: Whether the class is one of Altium's super classes
            (`SUPERCLASS=TRUE`, such as All Nets), which hold every object
            of their kind rather than listing members
        unique_id: Unique identifier

        _raw_record: Complete raw record dict

        # Access properties
        print(f"Class: {net_class.name} (Kind: {net_class.kind.name})")
        print(f"Members: {net_class.member_count}")

        # Serialize back
        record = net_class.to_record()
    """

    # Core properties
    name: str = ""
    kind: PcbNetClassKind | int = PcbNetClassKind.NET
    member_count: int = 0
    members: list[str] = field(default_factory=list)

    # Properties
    enabled: bool = True
    super_class: bool = False
    unique_id: str = ""

    # Raw record
    _raw_record: dict[str, Any] = field(default_factory=dict)
    # The record payload this object was read from; unchanged fields are
    # written back with its bytes.
    _source_payload: bytes | None = field(default=None, repr=False, compare=False)

    @classmethod
    def from_record(
        cls, record: dict[str, Any], source: bytes | None = None
    ) -> "AltiumPcbNetClass":
        """
        Parse net class from Classes6/Data text record.

        Args:
            record: Text record fields from `decode_pcb_text_records`.
            source: The record payload the fields were read from.

        Returns:
            AltiumPcbNetClass instance
        """
        net_class = cls(_raw_record=record.copy(), _source_payload=source)

        # Parse basic properties
        net_class.name = record.get("NAME", "")

        # Altium names class kinds 0 to 12 (the Classes6 record notes,
        # "Classes6/Data"); a value this enum lacks stays the raw integer
        # instead of reading as a net class.
        kind_val = parse_pcb_int_token(record.get("KIND", "")) or 0
        try:
            net_class.kind = PcbNetClassKind(kind_val)
        except ValueError:
            net_class.kind = kind_val

        # Parse members (M0, M1, M2, ...)
        members = []
        i = 0
        while f"M{i}" in record:
            member = record[f"M{i}"]
            members.append(member)
            i += 1
        net_class.members = members

        # Parse member count. Altium often omits MEMBERCOUNT even when M0, M1,
        # ... member keys are present, so derive the public count from members
        # when no explicit count exists.
        if "MEMBERCOUNT" in record:
            try:
                net_class.member_count = int(record.get("MEMBERCOUNT", 0))
            except ValueError:
                net_class.member_count = 0
        else:
            net_class.member_count = len(members)

        # Parse properties
        net_class.enabled = record.get("ENABLED", "TRUE") == "TRUE"
        super_class = next(
            (
                value
                for key, value in record.items()
                if str(key).upper() == "SUPERCLASS"
            ),
            "FALSE",
        )
        net_class.super_class = str(super_class).strip().upper() == "TRUE"
        net_class.unique_id = record.get("UNIQUEID", "")

        return net_class

    def to_record(self) -> dict[str, Any]:
        """
        Serialize net class to Classes6/Data text record format.

        Returns:
            Text record dict
        """
        record = self._raw_record.copy()

        # Update basic properties
        record["NAME"] = self.name
        record["KIND"] = str(int(self.kind))
        member_count = len(self.members) if self.members else self.member_count
        record["MEMBERCOUNT"] = str(member_count)

        # Update members
        for i, member in enumerate(self.members):
            record[f"M{i}"] = member

        # Update properties
        record["ENABLED"] = "TRUE" if self.enabled else "FALSE"
        if self.super_class or "SUPERCLASS" in record:
            record["SUPERCLASS"] = "TRUE" if self.super_class else "FALSE"
        if self.unique_id:
            record["UNIQUEID"] = self.unique_id

        return record

    def __repr__(self) -> str:
        """
        String representation.
        """
        kind_name = (
            self.kind.name
            if isinstance(self.kind, PcbNetClassKind)
            else str(int(self.kind))
        )

        return (
            f"AltiumPcbNetClass(name='{self.name}', kind={kind_name}, "
            f"members={self.member_count})"
        )
