# pcbdoc_xsignals_zstack_timing

Programmatically builds a **10-layer Megtron-6 / FR-408HR SerDes & DDR4**
`.PcbDoc` (`1.717 mm` thick) from scratch, runs **3D Z-stack multi-hop xSignal
timing**, evaluates **`MatchedLengths` and `BackDrilling` DRC** under both
Altium-compatible ([AOD-092](../../docs/altium_output_differences.md#aod-092))
and true layer-to-layer Z-axis modes, and back-annotates true layer-to-layer
Z-delays directly into `Vias6` `PropagationDelay`.

> **Technical Deep Dive:** For complete mathematical derivations, four-tier
> planar velocity resolution, `AOD-092` accounting, backdrill cut-conflict
> rules, and primary academic references, see the
> [3D Z-Stack Timing & Via-Stub Deep Dive](../../docs/zstack_timing.md).

## Why True Layer-to-Layer Z-Stack Timing Matters

On multi-layer high-speed PCBs, two legs of a differential pair or byte lane
often share identical planar trace lengths while transitioning to different
inner signal layers through full-board through-vias. When `Via.PropagationDelay`
is unset (`0.0 ps`), Altium Designer 26's delay-unit calculator contributes
**`0.0 ps`** for every via regardless of which inner layer the trace actually
exits on ([AOD-092](../../docs/altium_output_differences.md#aod-092)) —
omitting vertical Z-axis flight time completely.

In this 10-layer showcase board:

- **`SERDES_TX0_P`** (`U1-A1 → C1-1 → C1-2 → J1-1`) routes through series
  AC-coupling capacitor `C1` and transitions **`L1 → L3 (Mid-Layer 2)`** using
  through-vias (`3.504 ps` active Z-delay across both vias, vs. `0.000 ps`
  counted by unannotated Altium delay mode — a **`+3.504 ps`** True-Z delta).
- **`SERDES_TX0_N`** (`U1-A2 → C2-1 → C2-2 → J1-2`) has the exact same planar
  routing, but transitions deep to **`L8 (Mid-Layer 7)`** (`18.027 ps` active
  Z-delay across both vias, vs. `0.000 ps` in unannotated Altium delay mode —
  a **`+18.027 ps`** True-Z delta).
- Under **Altium delay mode before back-annotation**, `TX0_MatchedDelay`
  (`2.0 ps` tolerance) reports **`0.000 ps` skew — a false PASS**.
- Under **True-Z layer-to-layer mode** (`ViaTimingMode.TRUE_Z` / `--via-mode true-z`),
  Altium Monkey integrates the exact vertical travel across every dielectric ply
  between entry and exit copper layers, exposing **`14.523 ps` of hidden
  intra-pair skew** (`1 violation`).
- Writing each via's computed `true_z_delay_ps` back into `Vias6`
  `PropagationDelay` (`acr timing --back-annotate-vias -o out.PcbDoc`) surfaces
  the hidden skew directly in Altium's delay-unit DRC (**`14.466 ps`**,
  `1 violation`; Altium scales saved delays on partial-depth through-vias by
  `active_span / full_span`, whereas full-depth blind vias like `SERDES_RX0_P`
  match 1:1 at `3.504 ps` — see the
  [3D Z-Stack Timing & Via-Stub Deep Dive](../../docs/zstack_timing.md)).

## Physics & Equations

### 1. Multi-Ply Series-Capacitance Effective Permittivity

Between any two copper layers separated by dielectric plies of thickness $h_i$
and relative permittivity $\varepsilon_{r,i}$, vertical electric flux traverses
the plies in series [[1](#ref-1)]:

$$
\varepsilon_{r,\text{eff}} = \frac{\sum_i h_i}{\sum_i \dfrac{h_i}{\varepsilon_{r,i}}}
$$

### 2. True Layer-to-Layer Z-Axis Via Delay

Integrating vertical travel strictly between the entry copper mid-plane
$z_{\text{in}}$ and exit copper mid-plane $z_{\text{out}}$ (with exact SI speed
of light $c_0 = 0.299\,792\,458\text{ mm/ps}$ [[2](#ref-2)]):

$$
t_{\text{via},Z} = \frac{1}{c_0} \sum_k \Delta z_k \sqrt{\varepsilon_{r,k}}
$$

### 3. Quarter-Wave Stub Resonance Frequency

Any unused plated barrel segment of residual length $L_{\text{stub}}$ outside
the active outer-copper-face envelope $[z_{\min}, z_{\max}]$ (reduced by any
non-conflicting top or bottom backdrill pair) acts as an open-circuited
quarter-wave transmission-line stub [[3](#ref-3), [4](#ref-4)]. Using the
slowness-averaged effective permittivity
$\varepsilon_{r,\text{eff,stub}} = (c_0\, t_{\text{stub}} / L_{\text{stub}})^2$
over the stub's dielectric plies (matching Equation 2 so
$f_{\text{qtr}} = 1 / (4\, t_{\text{stub}})$), the first notch occurs at:

$$
f_{\text{qtr}} = \frac{c_0}{4\, L_{\text{stub}} \sqrt{\varepsilon_{r,\text{eff,stub}}}}
$$

For $L_{\text{stub}}$ in $\text{mm}$ and $c_0$ in $\text{mm/ps}$, multiplying by
$1000$ converts directly to $\text{GHz}$:
$f_{\text{qtr}}\,[\text{GHz}] = \frac{1000\, c_0}{4\, L_{\text{stub}} \sqrt{\varepsilon_{r,\text{eff,stub}}}}$.

### 4. Total Multi-Hop xSignal Flight Time

Across all routed copper hops, series passive components (`C1`, `C2`, `R1`, `R2`),
via Z-transitions, and `Pads6` SubRecord 5 die/package delays:

$$
t_{\text{total}} = t_{\text{pkg}} + \sum_l t_{\text{planar},l} + \sum t_{\text{via},Z}
$$

## Live Timing & Backdrill Results (10-Layer Megtron-6 Stack, 1.717 mm)

| xSignal | Via Regime | Planar (ps) | Die/Pkg (ps) | True-Z Via (ps) | Altium Via (ps) | Total True-Z (ps) | Total Altium (ps) | Δ (ps) | Residual Stub | f_qtr | BackDrill DRC |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| **`SERDES_TX0_P`** | Through `L1→L3`, BD `L10→L6` | 204.682 | 7.400 | 3.504 | 0.000 | 215.586 | 212.082 | +3.504 | 0.638 mm | 59.9 GHz | **FAIL** (2 vias > 0.35 mm) |
| **`SERDES_TX0_N`** | Through `L1→L8`, BD `L10→L6` | 204.682 | 7.400 | 18.027 | 0.000 | 230.109 | 212.082 | +18.027 | 0.282 mm | 138.2 GHz | **PASS** *(cut conflict in `timing`)* |
| **`SERDES_RX0_P`** | Blind `L1→L3` | 204.682 | 6.500 | 3.504 | 0.000 | 214.686 | 211.182 | +3.504 | 0.000 mm | none | **PASS** |
| **`SERDES_RX0_N`** | Through `L1→L5`, BD `L10→L6` | 206.323 | 6.500 | 9.676 | 0.000 | 222.498 | 212.823 | +9.676 | 0.170 mm | 229.0 GHz | **PASS** |

*Note:* `SERDES_TX0_N`'s `L10→L6` backdrill crosses active `L8`, so `timing` flags a backdrill `CONFLICT` and does not apply the cut; `BackDrilling` DRC evaluates only non-conflicting applied backdrills (the two `SERDES_TX0_P` vias with `0.638 mm > 0.350 mm`).

### Intra-Pair Skew Results (`TX0_MatchedDelay`, 2.0 ps Limit)

| Mode / Stage | `TX0_P` Total (ps) | `TX0_N` Total (ps) | Measured Skew | DRC Result |
| :--- | ---: | ---: | ---: | :--- |
| Altium Mode (before back-annotation, `Via = 0 ps`) | 212.082 | 212.082 | `0.000 ps` | PASS *(false clean)* |
| **True-Z Layer-to-Layer (`--via-mode true-z`)** | **215.586** | **230.109** | **`14.523 ps`** | **FAIL (1 violation)** |
| **Altium Mode (after `--back-annotate-vias` on 8 vias)** | **212.662** | **227.128** | **`14.466 ps`** | **FAIL (1 violation — proportional scaling)** |

## What It Shows

1. Authoring a 10-layer rigid stackup (`AltiumLayerStackDocument.from_rigid_layer_rows`) with both a blind via span (`Top Layer → Mid-Layer 2`) and a backdrill span (`Mid-Layer 5 → Bottom Layer`)
2. Authoring `Pads6` SubRecord 5 `pin_package_length_mils` and `propagation_delay_ps`, `Board6/Data` multi-hop `PINPAIR*` xSignals (`add_xsignal`), and multi-record `KIND=10` `SignalClasses` (`add_xsignal_class`)
3. Running `analyze_timing(..., TimingOptions(via_mode=ViaTimingMode.COMPARE))` and comparing `run_drc(..., via_timing_mode=ViaTimingMode.ALTIUM)` against `ViaTimingMode.TRUE_Z` on `MatchedLengths` and `BackDrilling`
4. Back-annotating true layer-to-layer Z-axis via delays into `Vias6` (`via.propagation_delay_ps = barrel.true_z_delay_ps`) and verifying Altium-mode DRC exposure of the hidden skew
5. Exporting the synthetic board layout (`serdes_ddr4_10layer_board.svg`) and timing/via-stack diagrams (`zstack_via_cross_section`, `altium_vs_true_z_skew`, `flight_time_budget_breakdown`)

## CLI Equivalent

Run the same analysis directly from the Python CLI (`acr`):

```powershell
# Compare True-Z vs. Altium-compatible timing and report stub resonances
acr timing examples/pcbdoc_xsignals_zstack_timing/output/serdes_ddr4_10layer.PcbDoc --via-mode compare --class SERDES_10G_LANE0

# Run MatchedLengths & BackDrilling DRC under True-Z physics
acr drc examples/pcbdoc_xsignals_zstack_timing/output/serdes_ddr4_10layer.PcbDoc --via-mode true-z

# Back-annotate true layer-to-layer Z-axis delay into every routed signal via
acr timing examples/pcbdoc_xsignals_zstack_timing/output/serdes_ddr4_10layer.PcbDoc --back-annotate-vias -o examples/pcbdoc_xsignals_zstack_timing/output/serdes_ddr4_10layer_back_annotated.PcbDoc
```

## Run

From the repository root:

```powershell
uv run python examples\pcbdoc_xsignals_zstack_timing\pcbdoc_xsignals_zstack_timing.py
```

## Output

The script writes:

```text
examples/pcbdoc_xsignals_zstack_timing/output/serdes_ddr4_10layer.PcbDoc
examples/pcbdoc_xsignals_zstack_timing/output/serdes_ddr4_10layer_back_annotated.PcbDoc
examples/pcbdoc_xsignals_zstack_timing/output/serdes_ddr4_10layer_board.svg
examples/pcbdoc_xsignals_zstack_timing/output/zstack_via_cross_section.svg
examples/pcbdoc_xsignals_zstack_timing/output/zstack_via_cross_section_dark.svg
examples/pcbdoc_xsignals_zstack_timing/output/altium_vs_true_z_skew.svg
examples/pcbdoc_xsignals_zstack_timing/output/altium_vs_true_z_skew_dark.svg
examples/pcbdoc_xsignals_zstack_timing/output/flight_time_budget_breakdown.svg
examples/pcbdoc_xsignals_zstack_timing/output/flight_time_budget_breakdown_dark.svg
examples/pcbdoc_xsignals_zstack_timing/output/timing_manifest.json
```

## References

<a id="ref-1"></a>
**[1] C. R. Paul**, *Analysis of Multiconductor Transmission Lines*, 2nd ed., Wiley-IEEE Press, 2008.

<a id="ref-2"></a>
**[2] BIPM**, *The International System of Units (SI)*, 9th ed., Bureau International des Poids et Mesures, Sèvres, France, 2019 ($c_0 = 299\,792\,458\text{ m/s}$ exact).

<a id="ref-3"></a>
**[3] D. M. Pozar**, *Microwave Engineering*, 4th ed., John Wiley & Sons, 2012.

<a id="ref-4"></a>
**[4] T. Kushta, K. Narita, T. Kaneko, T. Saeki & H. Tohya**, "Resonance Stub Effect in a Transition From a Through Via Hole to a Stripline in Multilayer PCBs," *IEEE Microwave and Wireless Components Letters*, vol. 13, no. 5, pp. 169–171, May 2003.
