"""Public regression coverage for SchLib and PcbLib modification fidelity."""

from __future__ import annotations

from pathlib import Path

import pytest

from altium_monkey import (
    AltiumPcbLib,
    AltiumSchLib,
    MechanicalLayerKind,
    PcbLayer,
    Rotation90,
    SchPointMils,
    make_sch_pin,
)


def test_schlib_dirty_save_preserves_description_and_implementation_edits(
    tmp_path: Path,
) -> None:
    src = tmp_path / "source.SchLib"
    lib = AltiumSchLib()
    sym = lib.add_symbol("U_DEMO", description="Original description")
    sym.add_pin(
        make_sch_pin(
            designator="1",
            name="IN",
            location_mils=SchPointMils.from_mils(0, 0),
            length_mils=200,
            orientation=Rotation90.DEG_0,
        )
    )
    sym.add_pin(
        make_sch_pin(
            designator="2",
            name="OUT",
            location_mils=SchPointMils.from_mils(0, -100),
            length_mils=200,
            orientation=Rotation90.DEG_0,
        )
    )
    sym.add_parameter("MPN", "DEMO-001", read_only=True)
    sym.add_footprint("FP_OLD", description="Old FP")
    lib.save(src)

    reopened = AltiumSchLib(src)
    s = reopened.symbols[0]
    s.implementations[0].model_name = "FP_NEW"
    s.remove_object(s.pins[1])
    out = tmp_path / "edited.SchLib"
    reopened.save(out)

    verify = AltiumSchLib(out)
    vs = verify.symbols[0]
    assert vs.description == "Original description"
    assert [p.designator for p in vs.pins] == ["1"]
    assert vs.implementations[0].model_name == "FP_NEW"


def test_pcblib_combine_split_and_add_footprints_from_preserve_profile(
    tmp_path: Path,
) -> None:
    lib_a = AltiumPcbLib()
    lib_a.set_mechanical_layer("MECHANICAL14", name="Top Assembly")
    lib_a.set_mechanical_layer("MECHANICAL15", name="Bottom Assembly")
    lib_a.set_mechanical_layer_pair("MECHANICAL14", "MECHANICAL15", pair_index=0)
    lib_a.set_mechanical_layer_kind(
        "MECHANICAL14", MechanicalLayerKind.ASSEMBLY_TOP
    )
    fp_a = lib_a.add_footprint("FP_A")
    fp_a.add_pad(
        designator="1",
        position_mils=(0, 0),
        width_mils=40,
        height_mils=40,
        layer=PcbLayer.TOP,
    )
    path_a = tmp_path / "a.PcbLib"
    lib_a.save(path_a)

    lib_b = AltiumPcbLib()
    fp_b = lib_b.add_footprint("FP_B")
    fp_b.add_pad(
        designator="1",
        position_mils=(0, 0),
        width_mils=50,
        height_mils=50,
        layer=PcbLayer.TOP,
    )
    fp_dup = lib_b.add_footprint("FP_A")
    fp_dup.add_pad(
        designator="1",
        position_mils=(10, 0),
        width_mils=60,
        height_mils=60,
        layer=PcbLayer.TOP,
    )
    path_b = tmp_path / "b.PcbLib"
    lib_b.save(path_b)

    # combine(base="first") preserves lib_a mechanical layer setup
    combined = AltiumPcbLib.combine([path_a, path_b])
    combined_path = tmp_path / "combined.PcbLib"
    combined.save(combined_path)
    reopened_combined = AltiumPcbLib(combined_path)
    assert reopened_combined.get_mechanical_layer_kind("MECHANICAL14") == (
        MechanicalLayerKind.ASSEMBLY_TOP
    )
    assert "FP_A" in reopened_combined.footprint_names()
    assert "FP_B" in reopened_combined.footprint_names()

    # add_footprints_from conflict policies
    target = AltiumPcbLib(path_a)
    with pytest.raises(ValueError, match="FP_A"):
        target.add_footprints_from(path_b, on_conflict="error")

    skipped = target.add_footprints_from(path_b, on_conflict="skip")
    assert [fp.name for fp in skipped] == ["FP_B"]

    suffixed = target.add_footprints_from(path_b, names=["FP_A"], on_conflict="suffix")
    assert [fp.name for fp in suffixed] == ["FP_A_2"]

    replaced = target.add_footprints_from(path_b, names=["FP_A"], on_conflict="replace")
    assert [fp.name for fp in replaced] == ["FP_A"]

    appended_path = tmp_path / "appended.PcbLib"
    target.save(appended_path)
    verify = AltiumPcbLib(appended_path)
    assert sorted(verify.footprint_names()) == ["FP_A", "FP_A_2", "FP_B"]
    assert verify.get_mechanical_layer_kind("MECHANICAL14") == (
        MechanicalLayerKind.ASSEMBLY_TOP
    )
