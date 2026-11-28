"""Public regression coverage for signal-harness geometry and direct contact."""

from __future__ import annotations

from pathlib import Path

from altium_monkey import (
    AltiumDesign,
    AltiumSchDoc,
    AltiumSchLib,
    Rotation90,
    SchHarnessConnectorSide,
    SchPointMils,
    SchRectMils,
    SheetEntrySide,
    make_sch_file_name,
    make_sch_harness_connector,
    make_sch_harness_entry,
    make_sch_harness_type,
    make_sch_net_label,
    make_sch_pin,
    make_sch_port,
    make_sch_sheet_entry,
    make_sch_sheet_name,
    make_sch_sheet_symbol,
    make_sch_signal_harness,
    make_sch_wire,
)
from altium_monkey.altium_prjpcb import AltiumPrjPcb

_WRAP_ENTRIES = (("X", 200, "PAIR"),)
_PAIR_ENTRIES = (("A", 100, ""), ("B", 300, ""))


def _pt(x_mils: int, y_mils: int) -> SchPointMils:
    return SchPointMils.from_mils(x_mils, y_mils)


def _wire(schdoc: AltiumSchDoc, start: tuple[int, int], end: tuple[int, int]) -> None:
    schdoc.add_object(make_sch_wire(points_mils=[_pt(*start), _pt(*end)]))


def _harness(
    schdoc: AltiumSchDoc, start: tuple[int, int], end: tuple[int, int]
) -> None:
    schdoc.add_object(make_sch_signal_harness(points_mils=[_pt(*start), _pt(*end)]))


def _connector(
    schdoc: AltiumSchDoc,
    type_name: str,
    left: int,
    top: int,
    master_side: SchHarnessConnectorSide,
    entries: tuple[tuple[str, int, str], ...],
) -> None:
    connector = make_sch_harness_connector(
        bounds_mils=SchRectMils.from_corners_mils(left, top, left + 400, top - 400),
        side=master_side,
        primary_position_mils=200,
    )
    for name, distance_mils, harness_type in entries:
        entry = make_sch_harness_entry(
            name=name,
            distance_from_top_mils=distance_mils,
        )
        if harness_type:
            entry.harness_type = harness_type
        connector.add_entry(entry)
    connector.set_type_label(
        make_sch_harness_type(text=type_name, location_mils=_pt(left, top - 450))
    )
    schdoc.add_object(connector)


def _make_resistor_lib(path: Path) -> Path:
    lib = AltiumSchLib()
    sym = lib.add_symbol("RES2")
    sym.add_pin(
        make_sch_pin(
            designator="1",
            name="1",
            location_mils=_pt(100, 0),
            length_mils=100,
            orientation=Rotation90.DEG_180,
        )
    )
    sym.add_pin(
        make_sch_pin(
            designator="2",
            name="2",
            location_mils=_pt(300, 0),
            length_mils=100,
            orientation=Rotation90.DEG_0,
        )
    )
    lib.save(path)
    return path


def _resistor(
    schdoc: AltiumSchDoc, lib_path: Path, designator: str, x_mils: int, y_mils: int
) -> None:
    schdoc.add_component_from_library(lib_path, "RES2", designator, x_mils, y_mils)


def test_harness_members_connect_by_signal_harness_geometry(tmp_path: Path) -> None:
    lib_path = _make_resistor_lib(tmp_path / "res.SchLib")

    child = AltiumSchDoc()
    child.add_object(
        make_sch_port(
            location_mils=_pt(1000, 5000),
            name="IN",
            width_mils=600,
            harness_type="WRAP",
        )
    )
    _harness(child, (1600, 5000), (2000, 5000))
    _connector(child, "WRAP", 2000, 5200, SchHarnessConnectorSide.LEFT, _WRAP_ENTRIES)
    _harness(child, (2400, 5000), (3000, 5000))
    _connector(child, "WRAP", 3000, 5200, SchHarnessConnectorSide.RIGHT, _WRAP_ENTRIES)
    _harness(child, (3400, 5000), (3800, 5000))
    child.add_object(
        make_sch_port(
            location_mils=_pt(3800, 5000),
            name="OUT",
            width_mils=600,
            harness_type="WRAP",
        )
    )
    child.save(tmp_path / "relay.SchDoc")

    parent = AltiumSchDoc()
    for index, y in ((0, 6000), (1, 4000)):
        symbol = make_sch_sheet_symbol(
            bounds_mils=SchRectMils.from_corners_mils(5000, y + 200, 6000, y - 400)
        )
        for name, side in (("IN", SheetEntrySide.LEFT), ("OUT", SheetEntrySide.RIGHT)):
            symbol.add_entry(
                make_sch_sheet_entry(
                    name=name,
                    side=side,
                    distance_from_top_mils=200,
                    harness_type="WRAP",
                )
            )
        symbol.set_sheet_name(
            make_sch_sheet_name(text=f"RELAY{index}", location_mils=_pt(5000, y + 250))
        )
        symbol.set_file_name(
            make_sch_file_name(text="relay.SchDoc", location_mils=_pt(5000, y - 450))
        )
        parent.add_object(symbol)
        _harness(parent, (4600, y), (5000, y))
        _connector(
            parent, "WRAP", 4200, y + 200, SchHarnessConnectorSide.RIGHT, _WRAP_ENTRIES
        )
        _harness(parent, (3800, y), (4200, y))
        _connector(
            parent, "PAIR", 3400, y + 200, SchHarnessConnectorSide.RIGHT, _PAIR_ENTRIES
        )
        _harness(parent, (6000, y), (6400, y))
        _connector(
            parent, "WRAP", 6400, y + 200, SchHarnessConnectorSide.LEFT, _WRAP_ENTRIES
        )
        _harness(parent, (6800, y), (7200, y))
        _connector(
            parent, "PAIR", 7200, y + 200, SchHarnessConnectorSide.LEFT, _PAIR_ENTRIES
        )
        for member, pin_y in enumerate((y + 100, y - 100)):
            _resistor(parent, lib_path, f"R{4 * index + member + 1}", 2800, pin_y)
            _wire(parent, (3200, pin_y), (3400, pin_y))
            output = f"R{4 * index + member + 3}"
            if index == 1 and member == 1:
                _resistor(parent, lib_path, output, 7600, pin_y)
            else:
                _resistor(parent, lib_path, output, 7800, pin_y)
                _wire(parent, (7600, pin_y), (7800, pin_y))

    parent.add_object(
        make_sch_port(
            location_mils=_pt(5600, 3400),
            name="LINK",
            width_mils=600,
            harness_type="WRAP",
        )
    )
    _harness(parent, (6200, 3400), (6200, 4000))
    parent.save(tmp_path / "parent.SchDoc")

    prj = AltiumPrjPcb.create_minimal("relay")
    prj.add_document("parent.SchDoc")
    prj.add_document("relay.SchDoc")
    prj.save(tmp_path / "relay.PrjPcb")

    compiled = AltiumDesign.from_prjpcb(tmp_path / "relay.PrjPcb").compile()
    multi_pin_nets = sorted(
        sorted(f"{t.designator}.{t.pin}" for t in net.terminals)
        for net in compiled.nets
        if net.scope == "compiled_flat" and len(net.terminals) > 1
    )
    assert multi_pin_nets == [
        ["R1.2", "R3.1"],
        ["R2.2", "R4.1"],
        ["R5.2", "R7.1"],
        ["R6.2", "R8.1"],
    ]


def test_direct_net_label_and_same_sheet_harness_ports(tmp_path: Path) -> None:
    lib_path = _make_resistor_lib(tmp_path / "res.SchLib")
    sheet = AltiumSchDoc()
    _connector(sheet, "PAIR", 2000, 5200, SchHarnessConnectorSide.RIGHT, _PAIR_ENTRIES)
    _harness(sheet, (2400, 5000), (2800, 5000))
    sheet.add_object(
        make_sch_port(
            location_mils=_pt(2800, 5000),
            name="BUS_LINK",
            width_mils=600,
            harness_type="PAIR",
        )
    )
    sheet.add_object(
        make_sch_port(
            location_mils=_pt(2800, 3000),
            name="BUS_LINK",
            width_mils=600,
            harness_type="PAIR",
        )
    )
    _harness(sheet, (3400, 3000), (3800, 3000))
    _connector(sheet, "PAIR", 3800, 3200, SchHarnessConnectorSide.LEFT, _PAIR_ENTRIES)
    sheet.add_object(make_sch_net_label(location_mils=_pt(4200, 3100), text="DIRECT_NL"))

    _resistor(sheet, lib_path, "R1", 1000, 1000)
    _wire(sheet, (1400, 1000), (1800, 1000))
    sheet.add_object(make_sch_net_label(location_mils=_pt(1600, 1000), text="DIRECT_NL"))

    _resistor(sheet, lib_path, "R2", 1400, 5100)
    _wire(sheet, (1800, 5100), (2000, 5100))

    sheet.save(tmp_path / "combo.SchDoc")
    prj = AltiumPrjPcb.create_minimal("combo")
    prj.add_document("combo.SchDoc")
    prj.save(tmp_path / "combo.PrjPcb")

    compiled = AltiumDesign.from_prjpcb(tmp_path / "combo.PrjPcb").compile()
    nets = {
        net.name: sorted(f"{t.designator}.{t.pin}" for t in net.terminals)
        for net in compiled.nets
        if net.scope == "compiled_flat" and len(net.terminals) > 1
    }
    assert nets == {"DIRECT_NL": ["R1.2", "R2.2"]}
