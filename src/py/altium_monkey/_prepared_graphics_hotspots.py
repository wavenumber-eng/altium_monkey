"""Retain actual source connection points beside a checked live graphics pair."""

from __future__ import annotations

from collections.abc import Mapping

from ._sch_source_admission import _SourceAdmission
from .altium_record_sch__harness_connector import AltiumSchHarnessConnector
from .altium_record_sch__harness_entry import AltiumSchHarnessEntry
from .altium_record_sch__pin import AltiumSchPin
from .altium_record_sch__port import AltiumSchPort
from .altium_record_sch__power_port import AltiumSchPowerPort
from .altium_record_sch__sheet_entry import AltiumSchSheetEntry
from .altium_record_sch__sheet_symbol import AltiumSchSheetSymbol
from .sch_paint_ir._producer_contacts import sheet_entry_contact_point
from .sch_paint_ir._producer_connections import native_point
from .sch_paint_ir._producer_harnessentry import harness_entry_point
from .sch_paint_ir._producer_placed_pin import placed_pin_end


def connection_point_mil(
    record: object, parents: Mapping[int, object | None], admission: _SourceAdmission
) -> tuple[float, float] | None:
    """Use Altium's pin end location and its entry/container location operations."""
    if isinstance(record, AltiumSchPin):
        point = placed_pin_end(record)
    elif isinstance(record, (AltiumSchPort, AltiumSchPowerPort)):
        point = native_point(record.location)
    else:
        owner = parents[id(record)]
        if isinstance(record, AltiumSchSheetEntry) and isinstance(
            owner, AltiumSchSheetSymbol
        ):
            point = sheet_entry_contact_point(record, owner, admission)
        elif isinstance(record, AltiumSchHarnessEntry) and isinstance(
            owner, AltiumSchHarnessConnector
        ):
            point = harness_entry_point(record, owner, admission)
        else:
            return None
    return point[0] / 10_000.0, point[1] / 10_000.0
