"""Programmatically build a 10-layer high-speed SerDes/DDR4 .PcbDoc, run 3D Z-stack
xSignal timing and MatchedLengths/BackDrilling DRC, back-annotate true layer-to-layer
via delays into Vias6, and export Paper & Dark engineering SVGs.

Run from the repository root:
    uv run python examples/pcbdoc_xsignals_zstack_timing/pcbdoc_xsignals_zstack_timing.py
"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass
from pathlib import Path

from altium_monkey.altium_layer_stack_document import (
    AltiumLayerStackDocument,
    AltiumRigidStackRowSpec,
)
from altium_monkey.altium_pcb_enums import ViaTimingMode
from altium_monkey.altium_pcb_rule import AltiumPcbRule
from altium_monkey.altium_pcbdoc import AltiumPcbDoc
from altium_monkey.altium_record_types import PcbLayer
from altium_monkey.drc import DrcOptions, DrcReport, run_drc
from altium_monkey.timing import (
    SignalTimingEntry,
    TimingOptions,
    TimingReport,
    analyze_timing,
)

EXAMPLE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = EXAMPLE_DIR / "output"

XSIGNAL_CLASS = "SERDES_10G_LANE0"


@dataclass(frozen=True)
class _SvgPalette:
    bg: str
    card_bg: str
    border: str
    ink: str
    muted: str
    grid: str
    copper: str
    plane: str
    prepreg: str
    core: str
    mask: str
    active: str
    stub: str
    backdrill: str
    altium_bar: str
    true_z_bar: str
    after_bar: str
    pkg_bar: str
    microstrip_bar: str
    stripline_bar: str
    tol_fill: str
    tol_stroke: str
    ok_badge: str
    fail_badge: str


PAPER_PALETTE = _SvgPalette(
    bg="#FAF9F5",
    card_bg="#FFFFFF",
    border="#D6D3C9",
    ink="#1C1917",
    muted="#57534E",
    grid="#E7E5DF",
    copper="#D97706",
    plane="#B45309",
    prepreg="#DDE9D5",
    core="#C6DAB9",
    mask="#2E7D32",
    active="#059669",
    stub="#DC2626",
    backdrill="#2563EB",
    altium_bar="#94A3B8",
    true_z_bar="#0F766E",
    after_bar="#D97706",
    pkg_bar="#6366F1",
    microstrip_bar="#0284C7",
    stripline_bar="#0F766E",
    tol_fill="#DCFCE7",
    tol_stroke="#16A34A",
    ok_badge="#15803D",
    fail_badge="#B91C1C",
)

DARK_PALETTE = _SvgPalette(
    bg="#0F141A",
    card_bg="#161D26",
    border="#2B3645",
    ink="#F1F5F9",
    muted="#94A3B8",
    grid="#232E3C",
    copper="#F59E0B",
    plane="#D97706",
    prepreg="#1E3028",
    core="#162620",
    mask="#15803D",
    active="#10B981",
    stub="#F87171",
    backdrill="#60A5FA",
    altium_bar="#64748B",
    true_z_bar="#14B8A6",
    after_bar="#F59E0B",
    pkg_bar="#818CF8",
    microstrip_bar="#38BDF8",
    stripline_bar="#14B8A6",
    tol_fill="#064E3B",
    tol_stroke="#34D399",
    ok_badge="#34D399",
    fail_badge="#F87171",
)


def _make_rule(fields: dict[str, str], index: int) -> AltiumPcbRule:
    base: dict[str, str] = {
        "SELECTION": "FALSE",
        "LAYER": "UNKNOWN",
        "LOCKED": "FALSE",
        "POLYGONOUTLINE": "FALSE",
        "USERROUTED": "TRUE",
        "UNIONINDEX": "0",
        "PRIMITIVELOCK": "TRUE",
        "ENABLED": "TRUE",
        "PRIORITY": "1",
        "COMMENT": "",
        "SCOPE2EXPRESSION": "All",
    }
    base.update(fields)
    return AltiumPcbRule.from_record(base, index=index)


def build_10layer_highspeed_stack() -> AltiumLayerStackDocument:
    """Create a 10-layer ~1.72 mm Megtron-6 / FR-408HR stackup with blind & backdrill spans."""
    stack = AltiumLayerStackDocument.from_rigid_layer_rows(
        name="10L-HighSpeed-Megtron6",
        rows=(
            AltiumRigidStackRowSpec.solder_mask("Top Solder", thickness_mils=0.6),
            AltiumRigidStackRowSpec.copper("Top Layer", thickness_mils=1.4),
            AltiumRigidStackRowSpec.prepreg(
                "Prepreg 1",
                thickness_mils=4.0,
                material="Megtron-6",
                dielectric_constant=3.7,
            ),
            AltiumRigidStackRowSpec.copper("Mid-Layer 1", thickness_mils=0.7),
            AltiumRigidStackRowSpec.core(
                "Core 1",
                thickness_mils=5.0,
                material="Megtron-6",
                dielectric_constant=3.7,
            ),
            AltiumRigidStackRowSpec.copper("Mid-Layer 2", thickness_mils=0.7),
            AltiumRigidStackRowSpec.prepreg(
                "Prepreg 2",
                thickness_mils=5.0,
                material="Megtron-6",
                dielectric_constant=3.7,
            ),
            AltiumRigidStackRowSpec.copper("Mid-Layer 3", thickness_mils=0.7),
            AltiumRigidStackRowSpec.core(
                "Core 2",
                thickness_mils=12.0,
                material="FR-408HR",
                dielectric_constant=4.0,
            ),
            AltiumRigidStackRowSpec.copper("Mid-Layer 4", thickness_mils=0.7),
            AltiumRigidStackRowSpec.prepreg(
                "Prepreg 3",
                thickness_mils=6.0,
                material="Megtron-6",
                dielectric_constant=3.7,
            ),
            AltiumRigidStackRowSpec.copper("Mid-Layer 5", thickness_mils=0.7),
            AltiumRigidStackRowSpec.core(
                "Core 3",
                thickness_mils=12.0,
                material="FR-408HR",
                dielectric_constant=4.0,
            ),
            AltiumRigidStackRowSpec.copper("Mid-Layer 6", thickness_mils=0.7),
            AltiumRigidStackRowSpec.prepreg(
                "Prepreg 4",
                thickness_mils=5.0,
                material="Megtron-6",
                dielectric_constant=3.7,
            ),
            AltiumRigidStackRowSpec.copper("Mid-Layer 7", thickness_mils=0.7),
            AltiumRigidStackRowSpec.core(
                "Core 4",
                thickness_mils=5.0,
                material="Megtron-6",
                dielectric_constant=3.7,
            ),
            AltiumRigidStackRowSpec.copper("Mid-Layer 8", thickness_mils=0.7),
            AltiumRigidStackRowSpec.prepreg(
                "Prepreg 5",
                thickness_mils=4.0,
                material="Megtron-6",
                dielectric_constant=3.7,
            ),
            AltiumRigidStackRowSpec.copper("Bottom Layer", thickness_mils=1.4),
            AltiumRigidStackRowSpec.solder_mask("Bottom Solder", thickness_mils=0.6),
        ),
    )
    return stack.with_via_span("Top Layer", "Mid-Layer 2").with_backdrill_span(
        "Mid-Layer 5", "Bottom Layer"
    )


def _add_comp_pad(
    doc: AltiumPcbDoc,
    *,
    comp_idx: int,
    designator: str,
    pos: tuple[float, float],
    net: str,
    width_mils: float = 24.0,
    height_mils: float = 24.0,
    shape: str = "RECTANGLE",
    pkg_mils: float = 0.0,
    pkg_ps: float = 0.0,
) -> None:
    pad = doc.add_pad(
        designator=designator,
        position_mils=pos,
        width_mils=width_mils,
        height_mils=height_mils,
        layer=PcbLayer.TOP,
        shape=shape,
        net=net,
        pin_package_length_mils=pkg_mils if pkg_mils > 0.0 else None,
        propagation_delay_ps=pkg_ps if pkg_ps > 0.0 else None,
    )
    pad.component_index = comp_idx


def _route_lane(
    doc: AltiumPcbDoc,
    *,
    y_mils: float,
    net_a: str,
    net_b: str,
    inner_layer: PcbLayer,
    via_end: PcbLayer,
    u1_idx: int,
    u1_pin: str,
    pass_idx: int,
    j1_idx: int,
    j1_pin: str,
    pkg_mils: float,
    pkg_ps: float,
    inner_end_x: float = 1350.0,
) -> None:
    doc.add_net(net_a)
    doc.add_net(net_b)
    _add_comp_pad(
        doc,
        comp_idx=u1_idx,
        designator=u1_pin,
        pos=(200.0, y_mils),
        net=net_a,
        width_mils=26.0,
        height_mils=26.0,
        shape="ROUND",
        pkg_mils=pkg_mils,
        pkg_ps=pkg_ps,
    )
    _add_comp_pad(
        doc,
        comp_idx=pass_idx,
        designator="1",
        pos=(420.0, y_mils),
        net=net_a,
        width_mils=24.0,
        height_mils=30.0,
        shape="RECTANGLE",
    )
    _add_comp_pad(
        doc,
        comp_idx=pass_idx,
        designator="2",
        pos=(480.0, y_mils),
        net=net_b,
        width_mils=24.0,
        height_mils=30.0,
        shape="RECTANGLE",
    )
    _add_comp_pad(
        doc,
        comp_idx=j1_idx,
        designator=j1_pin,
        pos=(1600.0, y_mils),
        net=net_b,
        width_mils=96.0,
        height_mils=30.0,
        shape="RECTANGLE",
    )

    doc.add_track(
        (200.0, y_mils), (420.0, y_mils), width_mils=5.0, layer=PcbLayer.TOP, net=net_a
    )
    doc.add_track(
        (480.0, y_mils), (600.0, y_mils), width_mils=5.0, layer=PcbLayer.TOP, net=net_b
    )
    doc.add_via(
        position_mils=(600.0, y_mils),
        diameter_mils=18.0,
        hole_size_mils=8.0,
        layer_start=PcbLayer.TOP,
        layer_end=via_end,
        net=net_b,
    )
    doc.add_track(
        (600.0, y_mils),
        (inner_end_x, y_mils),
        width_mils=5.0,
        layer=inner_layer,
        net=net_b,
    )
    doc.add_via(
        position_mils=(inner_end_x, y_mils),
        diameter_mils=18.0,
        hole_size_mils=8.0,
        layer_start=PcbLayer.TOP,
        layer_end=via_end,
        net=net_b,
    )
    doc.add_track(
        (inner_end_x, y_mils),
        (1600.0, y_mils),
        width_mils=5.0,
        layer=PcbLayer.TOP,
        net=net_b,
    )


def build_showcase_board(out_path: Path) -> AltiumPcbDoc:
    """Author the 10-layer SerDes/DDR4 showcase board and save to disk."""
    doc = AltiumPcbDoc()
    doc.set_outline_rectangle_mils(0.0, 0.0, 2000.0, 900.0)
    doc.set_layer_stack_document(build_10layer_highspeed_stack())

    doc.add_component(designator="U1", footprint="BGA256", position_mils=(165.0, 460.0))
    u1_idx = len(doc.components) - 1
    doc.add_component(
        designator="J1", footprint="CONN_EDGE", position_mils=(1740.0, 460.0)
    )
    j1_idx = len(doc.components) - 1
    passive_specs = [
        ("C1", "0402", 700.0),
        ("C2", "0402", 540.0),
        ("R1", "0402", 380.0),
        ("R2", "0402", 220.0),
    ]
    pass_indices: dict[str, int] = {}
    for ref, fp, y_pos in passive_specs:
        doc.add_component(designator=ref, footprint=fp, position_mils=(450.0, y_pos))
        pass_indices[ref] = len(doc.components) - 1

    # Lane 1: TX0_P - Through-via shallow L1->L3 (Mid2), 0.638 mm residual stub after L10->L6 BD
    _route_lane(
        doc,
        y_mils=700.0,
        net_a="TX0_P_PRE",
        net_b="TX0_P",
        inner_layer=PcbLayer.MID2,
        via_end=PcbLayer.BOTTOM,
        u1_idx=u1_idx,
        u1_pin="A1",
        pass_idx=pass_indices["C1"],
        j1_idx=j1_idx,
        j1_pin="1",
        pkg_mils=45.0,
        pkg_ps=7.40,
    )
    # Lane 2: TX0_N - Through-via deep L1->L8 (Mid7), 0.282 mm stub, planar-matched to TX0_P
    # under Altium delay mode (Via.PropagationDelay == 0), exposing 14.523 ps hidden skew under True-Z.
    _route_lane(
        doc,
        y_mils=540.0,
        net_a="TX0_N_PRE",
        net_b="TX0_N",
        inner_layer=PcbLayer.MID7,
        via_end=PcbLayer.BOTTOM,
        u1_idx=u1_idx,
        u1_pin="A2",
        pass_idx=pass_indices["C2"],
        j1_idx=j1_idx,
        j1_pin="2",
        pkg_mils=45.0,
        pkg_ps=7.40,
    )
    # Lane 3: RX0_P - Blind via L1->L3 (Mid2), zero stub (0.000 mm)
    _route_lane(
        doc,
        y_mils=380.0,
        net_a="RX0_P_PRE",
        net_b="RX0_P",
        inner_layer=PcbLayer.MID2,
        via_end=PcbLayer.MID2,
        u1_idx=u1_idx,
        u1_pin="B1",
        pass_idx=pass_indices["R1"],
        j1_idx=j1_idx,
        j1_pin="3",
        pkg_mils=40.0,
        pkg_ps=6.50,
    )
    # Lane 4: RX0_N - Through-via L1->L5 (Mid4) with bottom backdrill (Bottom->Mid5)
    _route_lane(
        doc,
        y_mils=220.0,
        net_a="RX0_N_PRE",
        net_b="RX0_N",
        inner_layer=PcbLayer.MID4,
        via_end=PcbLayer.BOTTOM,
        u1_idx=u1_idx,
        u1_pin="B2",
        pass_idx=pass_indices["R2"],
        j1_idx=j1_idx,
        j1_pin="4",
        pkg_mils=40.0,
        pkg_ps=6.50,
    )

    # Add Top Overlay silkscreen outlines and callouts for visual clarity
    def _silk_box(x0: float, y0: float, x1: float, y1: float) -> None:
        corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
        for i in range(4):
            doc.add_track(
                corners[i],
                corners[(i + 1) % 4],
                width_mils=6.0,
                layer=PcbLayer.TOP_OVERLAY,
            )

    # U1 BGA IC outline with Pin-1 chamfer
    _silk_box(70.0, 150.0, 260.0, 770.0)
    doc.add_track(
        (70.0, 725.0), (115.0, 770.0), width_mils=6.0, layer=PcbLayer.TOP_OVERLAY
    )
    doc.add_text(
        text="U1 (BGA256)",
        position_mils=(70.0, 796.0),
        height_mils=36.0,
        stroke_width_mils=5.5,
    )

    # J1 high-speed edge connector shroud extending to right board edge
    _silk_box(1535.0, 150.0, 1950.0, 770.0)
    doc.add_track(
        (1675.0, 150.0), (1675.0, 770.0), width_mils=5.0, layer=PcbLayer.TOP_OVERLAY
    )
    for y_pos in (700.0, 540.0, 380.0, 220.0):
        doc.add_track(
            (1675.0, y_pos - 12.0),
            (1950.0, y_pos - 12.0),
            width_mils=4.0,
            layer=PcbLayer.TOP_OVERLAY,
        )
        doc.add_track(
            (1675.0, y_pos + 12.0),
            (1950.0, y_pos + 12.0),
            width_mils=4.0,
            layer=PcbLayer.TOP_OVERLAY,
        )
    doc.add_text(
        text="J1 (EDGE)",
        position_mils=(1535.0, 796.0),
        height_mils=36.0,
        stroke_width_mils=5.5,
    )

    for ref, _fp, y_pos in passive_specs:
        _silk_box(390.0, y_pos - 28.0, 510.0, y_pos + 28.0)
        doc.add_text(
            text=ref,
            position_mils=(420.0, y_pos + 40.0),
            height_mils=32.0,
            stroke_width_mils=4.5,
        )
    for label, y_pos in (
        ("TX0_P  L1-L3 (MID2)", 700.0),
        ("TX0_N  L1-L8 (MID7)", 540.0),
        ("RX0_P  L1-L3 BLIND (MID2)", 380.0),
        ("RX0_N  L1-L5 BACKDRILL (MID4)", 220.0),
    ):
        doc.add_text(
            text=label,
            position_mils=(625.0, y_pos + 34.0),
            height_mils=26.0,
            stroke_width_mils=4.0,
        )

    doc.add_xsignal("SERDES_TX0_P", ["U1-A1", "C1-1", "C1-2", "J1-1"], color=0x0000D977)
    doc.add_xsignal("SERDES_TX0_N", ["U1-A2", "C2-1", "C2-2", "J1-2"], color=0x000077D9)
    doc.add_xsignal("SERDES_RX0_P", ["U1-B1", "R1-1", "R1-2", "J1-3"], color=0x0000A651)
    doc.add_xsignal("SERDES_RX0_N", ["U1-B2", "R2-1", "R2-2", "J1-4"], color=0x00D97706)
    doc.add_xsignal_class(
        XSIGNAL_CLASS,
        ["SERDES_TX0_P", "SERDES_TX0_N", "SERDES_RX0_P", "SERDES_RX0_N"],
    )
    doc.add_xsignal_class("SERDES_TX0_PAIR", ["SERDES_TX0_P", "SERDES_TX0_N"])

    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out_path)
    loaded = AltiumPcbDoc.from_file(out_path)
    loaded.rules.append(
        _make_rule(
            {
                "NAME": "TX0_MatchedDelay",
                "UNIQUEID": "MCH10G01",
                "SCOPE1EXPRESSION": "InxSignalClass('SERDES_TX0_PAIR')",
                "RULEKIND": "MatchedLengths",
                "USEDELAYUNITS": "TRUE",
                "DELAYTOLERANCE": "2.0ps",
                "CHECKNETSINDIFFPAIR": "FALSE",
                "CHECKDIFFPAIRVSDIFFPAIR": "FALSE",
                "CHECKOTHERS": "FALSE",
                "CHECKXSIGNALS": "TRUE",
            },
            index=len(loaded.rules),
        )
    )
    loaded.rules.append(
        _make_rule(
            {
                "NAME": "SerDes_MaxStub",
                "UNIQUEID": "BDR10G01",
                "SCOPE1EXPRESSION": "All",
                "RULEKIND": "BackDrilling",
                "MAXSTUBLENGTH": "0.35mm",
                "USETOPBACKDRILL": "FALSE",
                "USEBOTTOMBACKDRILL": "TRUE",
            },
            index=len(loaded.rules),
        )
    )
    loaded.save(out_path)
    return AltiumPcbDoc.from_file(out_path)


def _render_cross_section_column(
    parts: list[str],
    *,
    sig: SignalTimingEntry,
    title: str,
    subtitle: str,
    cx: float,
    top_i: int,
    exit_i: int,
    bot_i: int,
    bd_stop_i: int | None,
    layer_mid_y: list[float],
    p: _SvgPalette,
) -> None:
    """Append one via regime column and its footer card to the cross-section SVG."""
    v0 = sig.vias[0]
    y_top, y_exit, y_bot = layer_mid_y[top_i], layer_mid_y[exit_i], layer_mid_y[bot_i]
    parts.append(
        f'<line x1="{cx - 65:.1f}" y1="{y_top:.1f}" x2="{cx:.1f}" y2="{y_top:.1f}" '
        f'stroke="{p.active}" stroke-width="5" stroke-linecap="round"/>'
    )
    parts.append(
        f'<line x1="{cx:.1f}" y1="{y_exit:.1f}" x2="{cx + 65:.1f}" y2="{y_exit:.1f}" '
        f'stroke="{p.active}" stroke-width="5" stroke-linecap="round"/>'
    )
    parts.append(
        f'<rect x="{cx - 9:.1f}" y="{y_top - 4:.1f}" width="18" '
        f'height="{(y_bot - y_top) + 8:.1f}" rx="3" fill="{p.card_bg}" '
        f'stroke="{p.ink}" stroke-width="1.5"/>'
    )
    parts.append(
        f'<rect x="{cx - 7:.1f}" y="{y_top:.1f}" width="14" '
        f'height="{max(4.0, y_exit - y_top):.1f}" fill="{p.active}"/>'
    )
    if bot_i > exit_i:
        _render_via_stub_and_backdrill(
            parts,
            cx=cx,
            y_exit=y_exit,
            y_bot=y_bot,
            bd_stop_i=bd_stop_i,
            cut_conflict=v0.cut_conflict,
            layer_mid_y=layer_mid_y,
            p=p,
        )
    f_qtr = (
        f"f_qtr={v0.stub_quarter_wave_ghz:.1f} GHz"
        if v0.stub_quarter_wave_ghz is not None
        else "f_qtr=none"
    )
    stub_ok = (v0.worst_stub_mm <= 0.35) and not v0.cut_conflict
    badge_col = p.ok_badge if stub_ok else p.fail_badge
    status_text = (
        "CUT CONFLICT (L8 hit!)"
        if v0.cut_conflict
        else f"stub={v0.worst_stub_mm:.3f} mm ({f_qtr})"
    )
    parts.append(
        f'<rect x="{cx - 94:.1f}" y="392" width="188" height="68" rx="8" '
        f'fill="{p.card_bg}" stroke="{p.border}"/>'
    )
    parts.append(
        f'<text x="{cx:.1f}" y="410" text-anchor="middle" font-size="11.5" '
        f'font-weight="700" fill="{p.ink}">{html.escape(title)}</text>'
    )
    parts.append(
        f'<text x="{cx:.1f}" y="426" text-anchor="middle" font-size="10" '
        f'fill="{p.muted}">{html.escape(subtitle)} | Z/via={v0.true_z_delay_ps:.2f} ps</text>'
    )
    parts.append(
        f'<text x="{cx:.1f}" y="444" text-anchor="middle" font-size="10" '
        f'font-weight="700" fill="{badge_col}">{html.escape(status_text)}</text>'
    )


def _render_via_stub_and_backdrill(
    parts: list[str],
    *,
    cx: float,
    y_exit: float,
    y_bot: float,
    bd_stop_i: int | None,
    cut_conflict: bool,
    layer_mid_y: list[float],
    p: _SvgPalette,
) -> None:
    """Append unused stub barrel and optional backdrill cut overlay."""
    has_bd = bd_stop_i is not None
    bd_y = layer_mid_y[bd_stop_i] if bd_stop_i is not None else y_bot
    stub_end_y = bd_y if (has_bd and not cut_conflict) else y_bot
    parts.append(
        f'<rect x="{cx - 7:.1f}" y="{y_exit:.1f}" width="14" '
        f'height="{max(2.0, stub_end_y - y_exit):.1f}" fill="{p.stub}"/>'
    )
    if has_bd:
        bd_stroke = p.stub if cut_conflict else p.backdrill
        parts.append(
            f'<rect x="{cx - 11:.1f}" y="{bd_y:.1f}" width="22" '
            f'height="{y_bot - bd_y + 5:.1f}" fill="{bd_stroke}" '
            f'fill-opacity="0.30" stroke="{bd_stroke}" stroke-dasharray="4 3" '
            'stroke-width="1.8"/>'
        )


def _render_cross_section_svg(report: TimingReport, p: _SvgPalette) -> str:
    """Render Figure 1: 10-layer Z-stack cross-section with all 4 via transition regimes."""
    w, h = 980, 474
    top_y, stack_h = 84.0, 290.0
    layer_rows = [
        ("L1 Top (Sig)", 1.4, False),
        ("L2 GND1", 0.7, True),
        ("L3 Mid2 (Sig)", 0.7, False),
        ("L4 GND2", 0.7, True),
        ("L5 Mid4 (Sig)", 0.7, False),
        ("L6 Mid5 (Sig)", 0.7, False),
        ("L7 PWR1", 0.7, True),
        ("L8 Mid7 (Sig)", 0.7, False),
        ("L9 GND3", 0.7, True),
        ("L10 Bottom", 1.4, False),
    ]
    diel_mils = [4.0, 5.0, 5.0, 12.0, 6.0, 12.0, 5.0, 5.0, 4.0]
    total_mils = sum(r[1] for r in layer_rows) + sum(diel_mils)
    scale = stack_h / total_mils
    board_mils = report.board_thickness_mm / 0.0254

    y_cursor = top_y
    layer_mid_y: list[float] = []
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
        f'width="{w}" height="{h}" font-family="Inter,Segoe UI,Arial,sans-serif">',
        f'<rect width="{w}" height="{h}" rx="12" fill="{p.bg}"/>',
        f'<text x="28" y="34" font-size="18" font-weight="700" fill="{p.ink}">'
        "10-Layer Megtron-6 / FR-408HR Z-Stack Via Transitions &amp; Resonant Stubs</text>",
        f'<text x="28" y="54" font-size="12" fill="{p.muted}">'
        f"Board thickness: {report.board_thickness_mm:.3f} mm ({board_mils:.1f} mil) -- "
        "Active Z-path (green) vs. unused stub (red) vs. bottom backdrill (blue)</text>",
    ]
    sx, sw = 145.0, 815.0
    for idx, (label, cu_mil, is_plane) in enumerate(layer_rows):
        cu_h = max(4.0, cu_mil * scale)
        color = p.plane if is_plane else p.copper
        parts.append(
            f'<rect x="{sx:.1f}" y="{y_cursor:.1f}" width="{sw:.1f}" height="{cu_h:.1f}" '
            f'fill="{color}" opacity="0.88"/>'
        )
        mid_y = y_cursor + cu_h * 0.5
        layer_mid_y.append(mid_y)
        parts.append(
            f'<text x="136" y="{mid_y + 4:.1f}" text-anchor="end" font-size="11" '
            f'font-weight="600" fill="{p.ink}">{html.escape(label)}</text>'
        )
        y_cursor += cu_h
        if idx < len(diel_mils):
            dh = diel_mils[idx] * scale
            dcol = p.core if idx in (1, 3, 5, 7) else p.prepreg
            parts.append(
                f'<rect x="{sx:.1f}" y="{y_cursor:.1f}" width="{sw:.1f}" height="{dh:.1f}" '
                f'fill="{dcol}" opacity="0.72"/>'
            )
            y_cursor += dh

    by_name = {s.name: s for s in report.xsignals}
    columns = [
        (
            "SERDES_TX0_P",
            "TX0_P: Through Shallow",
            "L1 -> L3 (BD to L6)",
            245.0,
            0,
            2,
            9,
            5,
        ),
        (
            "SERDES_TX0_N",
            "TX0_N: Through Deep",
            "L1 -> L8 (BD conflict)",
            449.0,
            0,
            7,
            9,
            5,
        ),
        ("SERDES_RX0_P", "RX0_P: Blind Via", "L1 -> L3 (Mid2)", 653.0, 0, 2, 2, None),
        (
            "SERDES_RX0_N",
            "RX0_N: Backdrilled Via",
            "L1 -> L5 (BD to L6)",
            857.0,
            0,
            4,
            9,
            5,
        ),
    ]
    for sig_name, title, subtitle, cx, top_i, exit_i, bot_i, bd_stop_i in columns:
        _render_cross_section_column(
            parts,
            sig=by_name[sig_name],
            title=title,
            subtitle=subtitle,
            cx=cx,
            top_i=top_i,
            exit_i=exit_i,
            bot_i=bot_i,
            bd_stop_i=bd_stop_i,
            layer_mid_y=layer_mid_y,
            p=p,
        )
    parts.append("</svg>")
    return "\n".join(parts)


def _render_skew_comparison_svg(
    before: TimingReport,
    after: TimingReport,
    drc_altium_before: DrcReport,
    drc_true_z: DrcReport,
    drc_altium_after: DrcReport,
    p: _SvgPalette,
) -> str:
    """Render Figure 2: Altium Mode vs True-Z vs Back-Annotated Skew Comparison."""
    w, h = 980, 410
    b_map = {s.name: s for s in before.xsignals}
    a_map = {s.name: s for s in after.xsignals}
    tx_p, tx_n = b_map["SERDES_TX0_P"], b_map["SERDES_TX0_N"]
    tx_p_after, tx_n_after = a_map["SERDES_TX0_P"], a_map["SERDES_TX0_N"]
    skew_alt_before = abs(tx_n.total_delay_altium_ps - tx_p.total_delay_altium_ps)
    skew_true_z = abs(tx_n.total_delay_true_z_ps - tx_p.total_delay_true_z_ps)
    skew_alt_after = abs(
        tx_n_after.total_delay_altium_ps - tx_p_after.total_delay_altium_ps
    )

    max_ps = max(skew_alt_before, skew_true_z, skew_alt_after, 4.0) * 1.25
    x0, chart_w = 270.0, 560.0
    scale = chart_w / max_ps
    tol_x = x0 + 2.0 * scale

    rows = [
        (
            "Altium Mode (Before, Via = 0 ps)",
            skew_alt_before,
            p.altium_bar,
            "PASS (false clean!)"
            if drc_altium_before.active_violation_count == 0
            else "FAIL",
            drc_altium_before.active_violation_count == 0,
        ),
        (
            "True-Z Layer-to-Layer",
            skew_true_z,
            p.true_z_bar,
            f"FAIL ({drc_true_z.active_violation_count} violation)",
            drc_true_z.active_violation_count == 0,
        ),
        (
            "Altium Mode (After Back-Annotation)",
            skew_alt_after,
            p.after_bar,
            f"FAIL ({drc_altium_after.active_violation_count} violation -- scaled)",
            drc_altium_after.active_violation_count == 0,
        ),
    ]
    subtitle = (
        "Identical planar routing, shallow L1->L3 vs. deep L1->L8 through-vias -- "
        "back-annotation aligns Altium DRC with True-Z physics"
    )
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
        f'width="{w}" height="{h}" font-family="Inter,Segoe UI,Arial,sans-serif">',
        f'<rect width="{w}" height="{h}" rx="12" fill="{p.bg}"/>',
        f'<text x="28" y="34" font-size="18" font-weight="700" fill="{p.ink}">'
        "SERDES_TX0_P vs. SERDES_TX0_N Intra-Pair Delay Skew (2.0 ps Limit)</text>",
        f'<text x="28" y="54" font-size="12" fill="{p.muted}">{html.escape(subtitle)}</text>',
        f'<rect x="{x0:.1f}" y="84" width="{tol_x - x0:.1f}" height="240" '
        f'fill="{p.tol_fill}" opacity="0.55"/>',
        f'<line x1="{tol_x:.1f}" y1="78" x2="{tol_x:.1f}" y2="332" '
        f'stroke="{p.tol_stroke}" stroke-width="2" stroke-dasharray="5 4"/>',
        f'<text x="{tol_x + 6:.1f}" y="94" font-size="11" font-weight="700" '
        f'fill="{p.tol_stroke}">2.0 ps tolerance</text>',
    ]
    for tick in range(0, int(max_ps) + 1, 2):
        tx = x0 + tick * scale
        parts.append(
            f'<line x1="{tx:.1f}" y1="84" x2="{tx:.1f}" y2="324" stroke="{p.grid}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{tx:.1f}" y="346" text-anchor="middle" font-size="11" fill="{p.muted}">'
            f"{tick} ps</text>"
        )
    for idx, (label, val_ps, color, badge, is_ok) in enumerate(rows):
        y = 114.0 + idx * 74.0
        bar_w = max(4.0, val_ps * scale)
        parts.append(
            f'<text x="{x0 - 14:.1f}" y="{y + 22:.1f}" text-anchor="end" font-size="12.5" '
            f'font-weight="600" fill="{p.ink}">{html.escape(label)}</text>'
        )
        parts.append(
            f'<rect x="{x0:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="34" rx="6" fill="{color}"/>'
        )
        bcol = p.ok_badge if is_ok else p.fail_badge
        # Keep short-bar callouts strictly right of the dashed tolerance line so nothing collides.
        label_x = max(x0 + bar_w + 10.0, tol_x + 12.0)
        if label_x > x0 + bar_w + 12.0:
            parts.append(
                f'<line x1="{x0 + bar_w + 3:.1f}" y1="{y + 17:.1f}" '
                f'x2="{label_x - 5:.1f}" y2="{y + 17:.1f}" '
                f'stroke="{p.muted}" stroke-width="1" stroke-dasharray="2 2"/>'
            )
        parts.append(
            f'<text x="{label_x:.1f}" y="{y + 15:.1f}" font-size="12.5" '
            f'font-weight="700" fill="{p.ink}">{val_ps:.2f} ps</text>'
        )
        parts.append(
            f'<text x="{label_x:.1f}" y="{y + 31:.1f}" font-size="11" '
            f'font-weight="700" fill="{bcol}">{html.escape(badge)}</text>'
        )
    parts.append(
        f'<text x="28" y="384" font-size="11.5" fill="{p.muted}">'
        f"TX0_P: True-Z={tx_p.total_delay_true_z_ps:.2f} ps, Altium={tx_p.total_delay_altium_ps:.2f} ps  |  "
        f"TX0_N: True-Z={tx_n.total_delay_true_z_ps:.2f} ps, Altium={tx_n.total_delay_altium_ps:.2f} ps</text>"
    )
    parts.append("</svg>")
    return "\n".join(parts)


def _render_budget_breakdown_svg(report: TimingReport, p: _SvgPalette) -> str:
    """Render Figure 3: Stacked flight-time budget breakdown per xSignal."""
    w, h = 980, 420
    sigs: list[SignalTimingEntry] = list(report.xsignals)
    max_total = (
        max(max(s.total_delay_true_z_ps, s.total_delay_altium_ps) for s in sigs) * 1.15
    )
    x0, chart_w = 170.0, 660.0
    scale = chart_w / max_total

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
        f'width="{w}" height="{h}" font-family="Inter,Segoe UI,Arial,sans-serif">',
        f'<rect width="{w}" height="{h}" rx="12" fill="{p.bg}"/>',
        f'<text x="28" y="34" font-size="18" font-weight="700" fill="{p.ink}">'
        "Multi-Hop xSignal Flight-Time Budget Breakdown (ps)</text>",
        f'<text x="28" y="54" font-size="12" fill="{p.muted}">'
        "Die/Package (Pads6) + Microstrip + Stripline + Active Via Z-Delay (omitted by Altium when Via.PropagationDelay == 0)</text>",
    ]
    legend = [
        ("Die/Package", p.pkg_bar),
        ("Microstrip (Top)", p.microstrip_bar),
        ("Stripline (Inner)", p.stripline_bar),
        ("Active Via Z", p.active),
    ]
    lx = 28.0
    for lbl, col in legend:
        parts.append(
            f'<rect x="{lx:.1f}" y="68" width="14" height="12" rx="3" '
            f'fill="{col}" fill-opacity="0.95"/>'
        )
        parts.append(
            f'<text x="{lx + 20:.1f}" y="78" font-size="11.5" fill="{p.ink}">{html.escape(lbl)}</text>'
        )
        lx += 145.0

    for idx, sig in enumerate(sigs):
        y = 108.0 + idx * 68.0
        micro_ps = sum(seg.delay_ps for seg in sig.layers if seg.layer == "Top Layer")
        strip_ps = max(0.0, sig.planar_delay_ps - micro_ps)
        segments = [
            (sig.pad_package_delay_ps, p.pkg_bar),
            (micro_ps, p.microstrip_bar),
            (strip_ps, p.stripline_bar),
            (sig.true_via_delay_ps, p.active),
        ]
        parts.append(
            f'<text x="{x0 - 12:.1f}" y="{y + 20:.1f}" text-anchor="end" font-size="12.5" '
            f'font-weight="700" fill="{p.ink}">{html.escape(sig.name)}</text>'
        )
        parts.append(
            f'<text x="{x0 - 12:.1f}" y="{y + 36:.1f}" text-anchor="end" font-size="10.5" '
            f'fill="{p.muted}">viaZ={sig.true_via_delay_ps:.2f} ps</text>'
        )
        cx = x0
        for val_ps, col in segments:
            if val_ps <= 1e-4:
                continue
            sw = val_ps * scale
            parts.append(
                f'<rect x="{cx:.1f}" y="{y:.1f}" width="{sw:.1f}" height="34" '
                f'fill="{col}" fill-opacity="0.95" stroke="{p.bg}" stroke-width="1"/>'
            )
            cx += sw
        parts.append(
            f'<text x="{cx + 8:.1f}" y="{y + 15:.1f}" font-size="11.5" font-weight="700" '
            f'fill="{p.ink}">True-Z {sig.total_delay_true_z_ps:.1f} ps</text>'
        )
        parts.append(
            f'<text x="{cx + 8:.1f}" y="{y + 31:.1f}" font-size="10.5" fill="{p.muted}">'
            f"Altium {sig.total_delay_altium_ps:.1f} ps ({sig.delta_delay_ps:+.1f} ps)</text>"
        )
    parts.append("</svg>")
    return "\n".join(parts)


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    board_path = OUTPUT_DIR / "serdes_ddr4_10layer.PcbDoc"
    back_path = OUTPUT_DIR / "serdes_ddr4_10layer_back_annotated.PcbDoc"

    doc = build_showcase_board(board_path)
    timing_before = analyze_timing(
        doc, TimingOptions(via_mode=ViaTimingMode.COMPARE, class_filter=XSIGNAL_CLASS)
    )
    drc_alt_before = run_drc(
        doc,
        DrcOptions(
            enabled_rule_kinds=("MatchedLengths",),
            via_timing_mode=ViaTimingMode.ALTIUM,
        ),
    )
    drc_true_z = run_drc(
        doc,
        DrcOptions(
            enabled_rule_kinds=("MatchedLengths",),
            via_timing_mode=ViaTimingMode.TRUE_Z,
        ),
    )
    drc_backdrill = run_drc(doc, DrcOptions(enabled_rule_kinds=("BackDrilling",)))

    # Back-annotate every routed signal via with true layer-to-layer Z-axis delay
    annotated = 0
    for barrel in timing_before.barrels:
        if (
            barrel.kind == "via"
            and len(barrel.connected_layers) >= 2
            and barrel.true_z_delay_ps > 0.0
        ):
            doc.vias[barrel.record_index].propagation_delay_ps = barrel.true_z_delay_ps
            annotated += 1
    doc.save(back_path)

    doc_after = AltiumPcbDoc.from_file(back_path)
    timing_after = analyze_timing(
        doc_after,
        TimingOptions(via_mode=ViaTimingMode.COMPARE, class_filter=XSIGNAL_CLASS),
    )
    drc_alt_after = run_drc(
        doc_after,
        DrcOptions(
            enabled_rule_kinds=("MatchedLengths",),
            via_timing_mode=ViaTimingMode.ALTIUM,
        ),
    )

    svg_outputs = {
        "zstack_via_cross_section.svg": _render_cross_section_svg(
            timing_before, PAPER_PALETTE
        ),
        "zstack_via_cross_section_dark.svg": _render_cross_section_svg(
            timing_before, DARK_PALETTE
        ),
        "altium_vs_true_z_skew.svg": _render_skew_comparison_svg(
            timing_before,
            timing_after,
            drc_alt_before,
            drc_true_z,
            drc_alt_after,
            PAPER_PALETTE,
        ),
        "altium_vs_true_z_skew_dark.svg": _render_skew_comparison_svg(
            timing_before,
            timing_after,
            drc_alt_before,
            drc_true_z,
            drc_alt_after,
            DARK_PALETTE,
        ),
        "flight_time_budget_breakdown.svg": _render_budget_breakdown_svg(
            timing_before, PAPER_PALETTE
        ),
        "flight_time_budget_breakdown_dark.svg": _render_budget_breakdown_svg(
            timing_before, DARK_PALETTE
        ),
    }
    for name, content in svg_outputs.items():
        (OUTPUT_DIR / name).write_text(content, encoding="utf-8")

    # Export a multi-layer top-down SVG of the synthetic 10-layer board layout
    board_svg = doc.fab().to_svg(
        scale=8.0,
        layers=(
            "PROFILE",
            "BOTTOM",
            "MID7",
            "MID4",
            "MID2",
            "TOP",
            "TOPOVERLAY",
            "DRILLS",
        ),
        layer_colours={
            "PROFILE": "#16202A",
            "BOTTOM": "#475569",
            "MID7": "#38BDF8",
            "MID4": "#A855F7",
            "MID2": "#10B981",
            "TOP": "#F59E0B",
            "TOPOVERLAY": "#F8FAFC",
            "DRILLS": "#0B0F14",
        },
        clip_to_outline=True,
        clip_holes=True,
        metadata=True,
    )
    (OUTPUT_DIR / "serdes_ddr4_10layer_board.svg").write_bytes(
        board_svg["board.svg"].data
    )

    manifest = {
        "board": board_path.name,
        "back_annotated_board": back_path.name,
        "back_annotated_vias": annotated,
        "board_thickness_mm": timing_before.board_thickness_mm,
        "drc": {
            "matched_lengths_altium_before": drc_alt_before.active_violation_count,
            "matched_lengths_true_z": drc_true_z.active_violation_count,
            "matched_lengths_altium_after_back_annotation": drc_alt_after.active_violation_count,
            "backdrilling_violations": drc_backdrill.active_violation_count,
        },
        "xsignals_before": [
            {
                "name": s.name,
                "planar_delay_ps": round(s.planar_delay_ps, 3),
                "true_via_delay_ps": round(s.true_via_delay_ps, 3),
                "altium_via_delay_ps": round(s.altium_via_delay_ps, 3),
                "pad_package_delay_ps": round(s.pad_package_delay_ps, 3),
                "total_delay_true_z_ps": round(s.total_delay_true_z_ps, 3),
                "total_delay_altium_ps": round(s.total_delay_altium_ps, 3),
                "delta_delay_ps": round(s.delta_delay_ps, 3),
                "max_stub_mm": round(s.max_stub_mm, 3),
                "worst_stub_resonance_ghz": (
                    None
                    if s.worst_stub_resonance_ghz is None
                    else round(s.worst_stub_resonance_ghz, 2)
                ),
            }
            for s in timing_before.xsignals
        ],
    }
    (OUTPUT_DIR / "timing_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
