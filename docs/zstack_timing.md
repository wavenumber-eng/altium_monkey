# 3D Z-Stack Timing, xSignals & Via-Stub Deep Dive

This reference documents the physical models, multi-ply dielectric integration, planar slowness resolution, quarter-wave via-stub resonance analysis, 3D copper graph extraction, and timing DRC rules behind `altium_monkey.timing`, [`acr timing`](cli/commands/timing.md) / `x3 timing`, and the `Length`, `MatchedLengths`, and `BackDrilling` rules in [`acr drc`](cli/commands/drc.md) / `x3 drc`.

## 1. Introduction & Physical Scope

On multi-layer high-speed PCBs—DDR4/DDR5 memory buses, PCIe Gen4/Gen5/Gen6 lanes, and 10G–112G PAM4 SerDes links—2D planar trace-length matching breaks down as soon as signals change layers, route across mixed-dielectric stackups, pass through series AC-coupling passives, or inherit IC package flight-time skew [[7](#ref-7), [8](#ref-8)]. Equal routed millimetres on an outer coated microstrip and an inner stripline arrive tens of picoseconds apart because their effective permittivities differ by 30–40%. Equally important, two differential-pair legs with identical planar copper can accumulate more than $10\text{ ps}$ of hidden intra-pair skew when one leg exits a through-via on a shallow inner layer while its mate exits near the bottom of the board—and any unused plated barrel extending beyond the exit layer behaves as an open-circuited quarter-wave transmission-line stub that carves deep insertion-loss notches across the channel passband [[2](#ref-2), [10](#ref-10)].

The 3D Z-stack timing engine bridges pure 2D CAD length totals and full-wave 3D electromagnetic simulation. Operating directly on `.PcbDoc` stackups, rigid-flex substack regions, drill-pair definitions, copper primitives, and multi-hop xSignal pin chains, it computes deterministic layer-aware planar flight time, integrated vertical Z-axis via and plated-pad transit delay, backdrill-aware residual stub lengths, quarter-wave resonance frequencies, and intra-class / differential-pair skew.

### Entry Points & Runtime Velocity Backends

The engine exposes one shared physical specification across Python (`altium_monkey.timing` / `acr`) and the standalone native binary (`x3`):

- **Python API:** `analyze_timing(...)` and `inspect_timing_inventory(...)` in `altium_monkey.timing`, plus `Length`, `MatchedLengths`, and `BackDrilling` evaluators in `altium_monkey.drc`.
- **CLI Timing Analysis:** [`acr timing`](cli/commands/timing.md) and `x3 timing` for xSignal, net-class, differential-pair, and board-wide via/PTH stub analysis, JSON reporting (`timing.cli.a0`, `timing.list.a0`), and `Vias6` delay back-annotation (`--back-annotate-vias`).
- **CLI Timing DRC:** [`acr drc`](cli/commands/drc.md) and `x3 drc` for batch verification of `Length`, `MatchedLengths`, and `BackDrilling` rules.
- **Native 2D Quasi-TEM Field-Solver Velocity (`x3` only):** Both Python (`acr`) and native (`x3`) support `--velocity-source auto | profile | analytic`. Native `x3 timing` and `x3 drc` additionally accept `--velocity-source field-solver`, replacing closed-form planar equations with the built-in [2D quasi-TEM finite-volume field solver](impedance_solver.md) evaluated at the `Fast` mesh preset.

### Symbol & Output Glossary

| Parameter | Symbol | Units | Meaning & Source |
| --- | --- | --- | --- |
| Speed of light in vacuum | $c_0$ | $\text{mm/ps}$ | Exact SI constant $0.299\,792\,458\text{ mm/ps}$ [[12](#ref-12)] |
| Planar effective permittivity | $\varepsilon_{\text{eff}}$ | dimensionless | Layer- and width-dependent effective permittivity of a routed trace or arc |
| Planar propagation slowness | $s$ | $\text{ps/mm}$ | Inverse phase velocity $s = \sqrt{\varepsilon_{\text{eff}}} / c_0$ (`avg_slowness_ps_per_mm`) |
| Planar routed length & delay | $L_{\text{planar}},\, t_{\text{planar}}$ | $\text{mm},\, \text{ps}$ | Trimmed track, arc, and bridge copper totals summed across all layers |
| Die / IC package length & delay | $L_{\text{pkg}},\, t_{\text{pkg}}$ | $\text{mm},\, \text{ps}$ | Saved pad `PinPackageLength` and `PropagationDelay` (`pad_package_*`) |
| True-Z via transit length & delay | $L_{\text{via},Z},\, t_{\text{via},Z}$ | $\text{mm},\, \text{ps}$ | Mid-plane vertical transit length and dielectric-integrated delay between entry and exit copper layers |
| Altium-mode via length & delay | $L_{\text{via,Alt}},\, t_{\text{via,Alt}}$ | $\text{mm},\, \text{ps}$ | Altium Designer 26 compatible via length and delay accounting ([AOD-092](altium_output_differences.md#aod-092)) |
| True-Z vs. Altium delay delta | $\Delta t$ | $\text{ps}$ | Signed difference $t_{\text{total,True-Z}} - t_{\text{total,Altium}}$ (`delta_delay_ps`) |
| Intra-class / intra-pair skew | $\text{Skew}$ | $\text{ps}$ | $\max(t) - \min(t)$ across a class, or $\lvert t_P - t_N \rvert$ across a differential pair |
| Raw & residual via stub length | $L_{\text{stub,raw}},\, L_{\text{stub,res}}$ | $\text{mm}$ | Unused plated barrel measured between outer copper faces before and after valid backdrilling |
| Stub quarter-wave resonance | $f_{\text{qtr}}$ | $\text{GHz}$ | First open-stub short-circuit notch $c_0 / (4 L_{\text{stub,res}}\sqrt{\varepsilon_{r,\text{eff,stub}}})$ (`stub_quarter_wave_ghz`) |
| Backdrill cut conflict | `cut_conflict` | boolean | `True` when every candidate backdrill on a stub side crosses the active signal copper face by $> 1\text{ nm}$ |
| Velocity source | `velocity_provenance` | enum string | Source tier used per layer: `field_solver`, `board_profile`, `stackup_analytic`, or `default_fr4` |

---

## 2. Multi-Ply Stackup Model & Dielectric Aggregation

Before tracing any copper path, the timing engine compiles every physical substack in the board's `PcbLayerContext` into an immutable vertical Z-axis model.

### Nanometre Vertical Coordinate Convention

Each substack envelope assigns exact integer nanometre elevations $(z_{\text{top}}, z_{\text{bottom}})$ to every physical stack row, with $z = 0$ at the top exterior surface of the substack and **$z \le 0$ decreasing downward** through the board. Keeping integer nanometres eliminates floating-point accumulation drift across high-layer-count rigid-flex stacks.

The engine deliberately uses **two distinct copper reference surfaces** depending on the physical quantity being computed:

1. **Copper mid-planes** $z_{\text{mid}} = \tfrac{1}{2}(z_{\text{top}} + z_{\text{bottom}})$ serve as the integration endpoints for **vertical via and plated-pad transit length and delay** ([Section 4](#4-3d-z-axis-via-plated-pad-transit-integration)). Measuring from mid-plane to mid-plane matches the physical center of current turning from a horizontal trace into a vertical via barrel and matches Altium Designer's own connected-layer length span convention.
2. **Outer copper faces** ($z_{\text{top}}$ on the top side of the active span, $z_{\text{bottom}}$ on the bottom side) serve as the reference boundaries for **raw stubs, backdrill stop depths, cut-conflict checks, and residual stub lengths** ([Section 5](#5-via-stubs-backdrilling-quarter-wave-resonance-physics)). An open-circuited stub physically begins where the barrel exits the outermost active copper land, not at the mid-plane of that land.

### Multi-Ply Series-Capacitance Dielectric Aggregation

Real PCB fabricators routinely press multiple glass-weave prepreg sheets with different resin contents and permittivities (for example, one ply of 106 glass at $\varepsilon_r = 3.6$ stacked over one ply of 2116 glass at $\varepsilon_r = 4.0$) between two adjacent copper layers. Because vertical electric flux between parallel planes traverses stacked dielectric plies in **series**, the capacitances per unit area combine inversely:

$$\frac{1}{C_{\text{eq}}} = \sum_i \frac{h_i}{\varepsilon_0 \varepsilon_{r,i}} \implies \varepsilon_{r,\text{series}} = \frac{\sum_i h_i}{\sum_i \dfrac{h_i}{\varepsilon_{r,i}}}$$

The engine collects every positive-thickness non-solder-mask dielectric ply belonging to the `Dielectric`, `Adhesive`, or `Coverlay` physical families inside the vertical interval between two adjacent copper faces. Any ply whose saved dielectric constant is missing, non-finite, or below $1.0$ falls back to the standard FR-4 nominal permittivity $\varepsilon_r = 4.2$. The same series-capacitance formula is also used across the full substack to compute the substack's fallback average permittivity $\bar{\varepsilon}_{r,\text{stack}}$.

### Geometric Outer Solder-Mask Extraction

For top and bottom outer copper layers, conformal solder mask alters the fringing electric field above the trace. Rather than relying on layer-name string matching, the engine extracts outer solder mask **geometrically** from every `SolderMask` ply located outward of the outer copper face, applying a $1\,\mu\text{m}$ (`1000 nm`) overlap tolerance to accommodate rounded CAD stackup exports:

- **Top outer copper:** sums every `SolderMask` ply satisfying $z_{\text{bottom,sm}} \ge z_{\text{top,cu}} - 1000\text{ nm}$.
- **Bottom outer copper:** sums every `SolderMask` ply satisfying $z_{\text{top,sm}} \le z_{\text{bottom,cu}} + 1000\text{ nm}$.

When multiple solder-mask plies exist on one outer face, their thicknesses sum to $h_{\text{sm}} = \sum_i h_i$ and their effective permittivity uses thickness weighting (with fallback $\varepsilon_{r,\text{sm}} = 3.5$ whenever a ply's permittivity is missing or $< 1.0$):

$$\varepsilon_{r,\text{sm}} = \frac{\sum_i h_i \varepsilon_{r,i}}{\sum_i h_i}$$

Inner copper layers receive no solder-mask coating (no outer solder-mask thickness is applied).

### Rigid-Flex Multi-Substack Spatial Dispatch

Boards with rigid-flex or cavity substacks contain multiple `BoardRegions`, each bound to its own physical substack and layer envelope. For single-substack rigid boards, every primitive resolves directly in $O(1)$ to the single substack model. On multi-substack boards, each routed primitive is spatially dispatched against the board's region polygons using its representative board coordinate:

- **Tracks:** segment midpoint $\tfrac{1}{2}(\mathbf{p}_0 + \mathbf{p}_1)$.
- **Arcs:** angular midpoint $\mathbf{c} + R\bigl(\cos(\theta_0 + \tfrac{1}{2}\Delta\theta),\, \sin(\theta_0 + \tfrac{1}{2}\Delta\theta)\bigr)$.
- **Planar bridges:** bridge sample point (contact midpoint or pad/via center).
- **Vias and plated through-hole pads:** drill center $(x, y)$.

If a coordinate falls outside all named regions (for instance, on an unclosed outline), dispatch falls back cleanly to the board's primary substack.

---

## 3. Planar Propagation Velocity & Effective Permittivity

For any quasi-TEM PCB transmission line, the phase velocity $v_p = c_0 / \sqrt{\varepsilon_{\text{eff}}}$ determines the propagation slowness (delay per unit length) [[1](#ref-1), [2](#ref-2)]:

$$s = \frac{1}{v_p} = \frac{\sqrt{\varepsilon_{\text{eff}}}}{c_0}, \qquad c_0 = 0.299\,792\,458\text{ mm/ps}$$

where $c_0$ is the exact SI vacuum speed of light [[12](#ref-12)], giving $t_{\text{seg}} = L_{\text{seg}} \cdot s$ in picoseconds for any segment of length $L_{\text{seg}}$ in millimetres.

### Four-Tier Velocity Resolution Precedence

For every routed segment—identified by `(substack, layer, width_mm, is_differential)`—the velocity resolver selects slowness through a strict four-tier hierarchy, recording the exact tier in `velocity_provenance`:

1. **Tier 1 — 2D Quasi-TEM Field Solver (`field_solver`, native `x3` only):** Enabled only when the user explicitly requests `--velocity-source field-solver`. Each unique cross-section is solved once and cached by the built-in [2D quasi-TEM finite-volume field solver](impedance_solver.md) at the `Fast` mesh preset, capturing etched walls, conformal solder mask, differential odd-mode coupling, and multi-dielectric stacks. If a specific layer or geometry cannot be solved (for example, a layer lacking any reference plane), the resolver falls back **directly to Tier 3 (`stackup_analytic`) and then Tier 4 (`default_fr4`)**, intentionally skipping saved board profiles so field-solver runs never silently mix in stale CAD profile tables.
2. **Tier 2 — Saved Board Impedance Profiles (`board_profile`):** When `--velocity-source` is `auto` (default) or `profile`, the resolver queries enabled saved impedance-profile propagation entries (`V9_TRACEIMPEDANCE*`) stored inside the `.PcbDoc`. Altium stores propagation slowness in nanoseconds per inch ($\text{ns/in} \equiv \text{ps/mil}$), which converts to $\text{ps/mm}$ and back-derived effective permittivity as:
   $$s\,[\text{ps/mm}] = \text{delay}_{\text{ns/in}} \times \frac{1000}{25.4}, \qquad \varepsilon_{\text{eff}} = (s \cdot c_0)^2$$
   Candidate profiles on the matching layer (filtering out entries bound to a different substack GUID) are ranked lexicographically by the tuple:
   $$\bigl(\text{diff\_penalty},\; \text{width\_missing},\; \lvert w_{\text{mil}} - w_{\text{profile,mil}} \rvert\bigr)$$
   where `diff_penalty` is `0` for an exact single-ended/differential match, `1` if the profile's mode flag is unspecified, and `2` for a mode mismatch, and `width_missing` is `0` when the profile records a finite trace width and `1` otherwise.
   - **`thin_outer_mask` Auto-Mode Bypass:** Under `--velocity-source auto`, saved board impedance profiles on outer single-ended layers are **bypassed in favor of Tier 3 (`stackup_analytic`)** whenever all five conjuncts hold simultaneously:
     1. Velocity preference is `auto` (explicit `--velocity-source profile` **never** bypasses saved profiles),
     2. The trace lies on an outer copper face (`Top` or `Bottom`),
     3. The net is single-ended (`not is_differential`),
     4. Both outer solder-mask thickness and copper thickness are strictly positive ($h_{\text{sm}} > 10^{-6}\text{ mm}$ and $t_{\text{cu}} > 10^{-6}\text{ mm}$), and
     5. The solder mask is thinner than the outer copper foil ($h_{\text{sm}} < t_{\text{cu}}$). This guard prevents legacy thin-mask profile tables—which often approximate solder mask as a flat planar blanket over the laminate rather than a thin conformal coat—from skewing single-ended outer-layer timing in `auto` mode.
3. **Tier 3 — Closed-Form Stackup Analytic (`stackup_analytic`):** Used whenever `--velocity-source analytic` is selected, no saved profile matches, or the `thin_outer_mask` auto bypass triggers.
4. **Tier 4 — Legacy FR-4 Fallback (`default_fr4`):** Used only when a board lacks valid dielectric heights for a layer. Outer layers take the classic IPC-2141 / MECL microstrip rule of thumb [[6](#ref-6)]:
   $$\varepsilon_{\text{eff,outer}} = 0.475\,\varepsilon_r + 0.67 = 0.475(4.2) + 0.67 = 2.665 \quad (s \approx 5.445\text{ ps/mm})$$
   and inner layers take $\varepsilon_{\text{eff,inner}} = 4.2$ ($s \approx 6.836\text{ ps/mm}$).

### Closed-Form Analytic Equations (Tier 3)

#### Bare Outer Microstrip (Hammerstad 1975 + Bahl–Garg Thickness Correction)

For a trace of width $w$ and copper thickness $t_{\text{cu}}$ over a dielectric height $H$ of series-effective permittivity $\varepsilon_r$, the engine clamps $h = \max(H,\, 10^{-4}\text{ mm})$ and $u = \max(\max(w,\, 10^{-4}\text{ mm}) / h,\, 10^{-3})$ to remain finite on degenerate geometry, and evaluates Hammerstad's (1975) classic microstrip permittivity formula [[3](#ref-3)] with the Bahl–Garg / Hammerstad–Bekkadal finite strip-thickness correction [[3](#ref-3), [4](#ref-4)]:

$$\varepsilon_{\text{eff,0}}(u) = \frac{\varepsilon_r + 1}{2} + \frac{\varepsilon_r - 1}{2}\!\left[\left(1 + \frac{12}{u}\right)^{-1/2} + 0.04(1 - u)^2\,\mathbf{1}_{u < 1}\right]$$

$$\Delta\varepsilon_t = \frac{(\varepsilon_r - 1)(t_{\text{cu}} / h)}{4.6\sqrt{u}}\,\mathbf{1}_{t_{\text{cu}} > 0}, \qquad \varepsilon_{\text{bare}} = \max\!\left(\varepsilon_{\text{eff,0}}(u) - \Delta\varepsilon_t,\; 1.0\right)$$

Two deliberate implementation details distinguish this formula from textbook variants:

- **Un-widened aspect ratio $u = w/h$:** Unlike Bahl–Garg eq. (3) [[4](#ref-4)]—which also substitutes a thickness-widened effective width $w_{\text{eff}}(t)$ into $\varepsilon_{\text{eff,0}}$—the timing engine applies $\Delta\varepsilon_t$ directly to the nominal ratio $u = w/h$. Because increasing copper thickness raises the upper trace face further into air (lowering $\varepsilon_{\text{eff}}$), subtracting $\Delta\varepsilon_t$ captures the dominant physical correction cleanly without iterative width expansion.
- **Comparison with the 2D field solver's analytic cross-check:** The companion [Impedance Field Solver Deep Dive](impedance_solver.md) uses the later Hammerstad & Jensen (1980) $(1 + 10/u)^{-a(u)b(\varepsilon_r)}$ formulation [[3](#ref-3)] strictly as an independent bare-line benchmark cross-check. When sub-picosecond agreement with full 2D conformal electrostatics is needed, select `--velocity-source field-solver` in `x3`.

#### Coated Outer Microstrip (Engine-Calibrated Conformal Mask Model)

When an outer **single-ended** trace is covered by a valid solder mask ($h_{\text{sm}} > 10^{-6}\text{ mm}$, $\varepsilon_{\text{sm}} > 1.0$), the mask displaces part of the upper air region, raising $\varepsilon_{\text{eff}}$ toward the substrate permittivity. The engine computes the air-filled field fraction $f_{\text{air}}$ and an exponential conformal fill factor $f_{\text{fill}}$:

$$f_{\text{air}} = \max\!\left(\frac{\varepsilon_r - \varepsilon_{\text{bare}}}{\max(\varepsilon_r - 1,\, 10^{-6})},\; 0\right), \qquad f_{\text{fill}} = 1 - \exp\!\left(-2.20\,\frac{h_{\text{sm}}}{h}\right)$$

$$\varepsilon_{\text{eff}} = \max\!\left(\varepsilon_{\text{bare}} + 0.48\, f_{\text{air}}\,(\varepsilon_{\text{sm}} - 1)\, f_{\text{fill}},\; 1.0\right)$$

The constants $0.48$ and $2.20$ are **engine-calibrated empirical semi-analytic parameters** fitted against 2D conformal-mask field-solver evaluations across standard PCB outer-layer aspect ratios. **Differential outer traces intentionally retain $\varepsilon_{\text{bare}}$** in the analytic tier: in odd mode, intense horizontal electric flux concentrates inside the narrow inter-trace gap (partially air-filled above thin conformal solder mask), keeping odd-mode $\varepsilon_{\text{eff}}$ markedly lower than single-ended coated microstrip; exact coated differential coupling is deferred to `--velocity-source field-solver` [[2](#ref-2), [5](#ref-5)].

#### Inner Stripline (Parallel-Plate Electrostatic Limit)

For inner copper layers bounded above by dielectric $(h_1, \varepsilon_{r,1})$ and below by dielectric $(h_2, \varepsilon_{r,2})$ (with $h_1, h_2 > 10^{-6}\text{ mm}$), the engine weights the two dielectrics by their parallel-plate per-unit-width capacitances ($C_k \propto \varepsilon_{r,k} / h_k$) [[5](#ref-5)]:

$$\varepsilon_{\text{eff}} = \frac{\dfrac{\varepsilon_{r,1}}{h_1} + \dfrac{\varepsilon_{r,2}}{h_2}}{\dfrac{1}{h_1} + \dfrac{1}{h_2}}$$

This expression is **exact** for any homogeneous stripline ($\varepsilon_{r,1} = \varepsilon_{r,2} \implies \varepsilon_{\text{eff}} = \varepsilon_r$, regardless of vertical offset) and provides a clean first-order parallel-plate ($w \gg h_1, h_2$) approximation for dual-dielectric asymmetric stripline. If only one adjacent dielectric is present in the stackup, that dielectric's permittivity is returned directly.

![Planar effective permittivity versus trace aspect ratio and conformal solder-mask thickness](../assets/images/zstack_timing/planar_er_eff_curves.svg)

*Figure 3.1: Closed-form planar effective permittivity and slowness curves computed directly from the timing engine ($H = 0.10\text{ mm}$, $t_{\text{cu}} = 0.035\text{ mm}$, $\varepsilon_r = 4.2$, $\varepsilon_{\text{sm}} = 3.5$). Left (a): $\varepsilon_{\text{eff}}$ vs. trace aspect ratio $u = w/h$ comparing homogeneous stripline ($\varepsilon_r = 4.20$, $6.84\text{ ps/mm}$), dual-dielectric asymmetric stripline ($\varepsilon_{\text{eff}} = 4.00$, $6.67\text{ ps/mm}$), coated single-ended microstrip ($h_{\text{sm}} = 25\,\mu\text{m}$), bare / differential microstrip, and the FR-4 outer fallback ($2.665$, $5.45\text{ ps/mm}$). Right (b): coated outer microstrip $\varepsilon_{\text{eff}}$ vs. normalized solder-mask thickness $h_{\text{sm}}/h$ at $w/h = 1.5$, highlighting the `thin_outer_mask` `auto`-mode bypass zone ($0 < h_{\text{sm}} < t_{\text{cu}}$), exponential fill saturation toward $\varepsilon_{\text{sat}} = 3.409$, and the single-ended vs. odd-mode differential-pair split [[3](#ref-3), [4](#ref-4), [5](#ref-5), [6](#ref-6)].*

---

## 4. 3D Z-Axis Via & Plated-Pad Transit Integration

Whenever a signal transitions vertically through a plated via barrel or a plated multi-layer through-hole pad, the electromagnetic wave propagates vertically between the entry and exit copper layers through every intervening core and prepreg ply [[7](#ref-7), [8](#ref-8)].

### Precomputed Layer-Pair (N×N) Mid-Plane Vertical Delay Integration

For every substack with $N$ copper layers, the engine precomputes a symmetric $N \times N$ table of vertical transit lengths $L_{\text{tot}}$ and delays $t_Z$ between copper mid-planes $z_a = z_{\text{mid}}(i)$ and $z_b = z_{\text{mid}}(j)$. Over any vertical interval $[z_{\text{lo}}, z_{\text{hi}}]$ of total thickness $L_{\text{tot}} = (z_{\text{hi}} - z_{\text{lo}}) / 10^6\text{ mm}$, the engine clips every non-solder-mask dielectric slice $[z_{\text{bot},k}, z_{\text{top},k}]$ against $[z_{\text{lo}}, z_{\text{hi}}]$:

$$L_{\text{cov}} = \sum_k \Delta z_k, \qquad S_{\text{cov}} = \sum_k \Delta z_k \sqrt{\varepsilon_{r,k}}, \qquad L_{\text{uncov}} = \max(L_{\text{tot}} - L_{\text{cov}},\, 0)$$

Inside the copper land half-thicknesses at the entry and exit layers—and through the antipad clearances of any skipped intermediate planes—the vertical wave travels through resin-filled antipads rather than through solid copper. The engine assigns the uncovered thickness $L_{\text{uncov}}$ the local slowness-averaged permittivity $\varepsilon_{r,\text{local}}$ of the covered dielectric plies (or $\bar{\varepsilon}_{r,\text{stack}}$ if $L_{\text{cov}} \le 10^{-9}\text{ mm}$):

$$\varepsilon_{r,\text{local}} = \left(\frac{S_{\text{cov}}}{L_{\text{cov}}}\right)^2, \qquad t_Z = \frac{S_{\text{cov}} + L_{\text{uncov}}\sqrt{\varepsilon_{r,\text{local}}}}{c_0}$$

Notice a clean algebraic identity whenever the dielectric slices are non-overlapping and $L_{\text{cov}} > 0$: because $L_{\text{cov}} + L_{\text{uncov}} = L_{\text{tot}}$, substituting $\sqrt{\varepsilon_{r,\text{local}}} = S_{\text{cov}} / L_{\text{cov}}$ simplifies the delay directly to:

$$t_Z = \frac{L_{\text{tot}}}{c_0}\cdot\frac{S_{\text{cov}}}{L_{\text{cov}}}, \qquad \varepsilon_{r,\text{eff},Z} = \left(\frac{t_Z \cdot c_0}{L_{\text{tot}}}\right)^2 = \varepsilon_{r,\text{local}}$$

Equivalently, every micron of antipad thickness inherits the exact slowness average of the surrounding laminate plies spanned by the transition, guaranteeing strictly monotonic, positive delay even across thin intermediate planes.

### Blind, Buried & Through-Hole Drill-Pair Resolution

Each via's physical drill span `[span_top, span_bottom]` is resolved from its start and end layers against the substack's drill pairs in `PcbLayerContext`:

- **Exact drill-pair match:** Blind, buried, microvia, and through-hole spans map directly to their ordered spanned copper layers.
- **Provisional & ambiguous spans:** Because Altium's `Vias6` stream stores legacy 1-byte start/end layers, extended V7 layers (such as `Mid31+`) clamp to a placeholder byte (`31`). The resolver maps such vias provisionally against declared drill pairs (`provisional_span = True`), flags `ambiguous_span = True` if multiple drill pairs collide on the same placeholder byte, and falls back to `[top_copper, bottom_copper]` if no drill pair matches (surfacing a diagnostic on the timing report).
- **Plated through-hole pads:** Multi-layer pads with `is_plated = True` and positive `hole_size` are modeled as full-substack plated barrels `[top_copper, bottom_copper]` capable of vertical layer transitions and stub analysis.

### True-Z vs. Altium-Compatibility Accounting (`AOD-092`)

A central engineering difference documented in [AOD-092](altium_output_differences.md#aod-092) governs how vias contribute to signal length and propagation delay in Altium Designer 26 versus True-Z physics:

| Element / Condition | True-Z Mode (`--via-mode true-z`) | Altium Compatibility Mode (`--via-mode altium`) |
| --- | --- | --- |
| **Via with `Via.PropagationDelay == 0`** | Length $= L_{\text{active}}$; Delay $= t_{\text{via},Z}$ (integrated mid-plane delay) | Length $= L_{\text{active}}$ ($0.0\text{ mm}$ on 1-connected-layer untraced standalone barrels in both `timing` and DRC); **Delay $= 0.0\text{ ps}$** (Altium Designer 26 does not synthesize via delay from the stackup). |
| **Via with `Via.PropagationDelay` $t_{\text{saved}} > 0$** | Length $= L_{\text{active}}$; Delay $= t_{\text{via},Z}$ (stackup physics) | Length $= L_{\text{active}}$; Delay $= t_{\text{saved}} \cdot \operatorname{clamp}\!\left(\dfrac{L_{\text{active}}}{L_{\text{full}}},\, 0,\, 1\right)$ on traced hops and multi-layer connected barrels. On 1-connected-layer untraced standalone barrels, `timing` uses $L_{\text{full}}$ (returning $t_{\text{saved}}$ unscaled) whereas DRC uses $0.0\text{ mm}$ (returning $0.0\text{ ps}$); when $L_{\text{full}} \le 10^{-6}\text{ mm}$, both return $t_{\text{saved}}$ unscaled. |
| **Plated TH pad barrel transition** | Length $= L_{\text{active}}$; Delay $= t_{\text{pad},Z}$ | Length $= L_{\text{active}}$; **Via delay $= 0.0\text{ ps}$** (saved pad `PropagationDelay` is counted once in `pad_package_delay_ps`). |
| **Direct same-layer pad-to-pad / pad-to-via / via-to-via link** | Length $= d$; Delay $= d \cdot s$ | Length $= d$; **Delay $= 0.0\text{ ps}$** (matching Altium's pin-pair delay calculator). |

#### Honest `--back-annotate-vias` Interaction

Passing `--back-annotate-vias -o out.PcbDoc` to `acr timing` or `x3 timing` writes each routed signal via's computed $\max(t_{\text{via},Z})$ into the via's `PropagationDelay` field (`f32` seconds in `Vias6`). Because Altium Designer 26 applies the proportional scaling factor $\operatorname{clamp}(L_{\text{active}} / L_{\text{full}}, 0, 1)$ whenever `Via.PropagationDelay > 0`:

- **Full-depth vias** (through-vias transitioning `Top ↔ Bottom`, or blind/buried vias traversing their entire drill pair so $L_{\text{active}} = L_{\text{full}}$) achieve **exact 1:1 parity** between True-Z and Altium's delay-unit DRC after back-annotation.
- **Partial-depth through-vias** ($L_{\text{active}} < L_{\text{full}}$, such as an `L1 → L3` transition on a full-board `L1..L6` through-via) are scaled by Altium to $t_{\text{via},Z} \cdot (L_{\text{active}} / L_{\text{full}})$ rather than $t_{\text{via},Z}$ directly. Even with proportional scaling, back-annotation exposes large shallow-vs-deep intra-pair Z-axis skews that were completely invisible at `0.0 ps` (see [Figure 6.1](#6-xsignal-graph-topology-copper-trimming-path-extraction) and the 10-layer example), while `--via-mode true-z` always reports the exact unscaled layer-to-layer physics.

### Unified Worked 6-Layer Numeric Example

To trace every formula end-to-end with exact numbers, consider the symmetric **6-layer, $1.590\text{ mm}$** stackup drawn in Figure 4.1 (`0.020 mm` top/bottom solder mask at $\varepsilon_r = 3.5$; six `0.035 mm` / 1 oz copper layers `L1..L6`; dual-ply `Prepreg 1` and `Prepreg 3` of `0.060 mm` at $\varepsilon_r = 3.6$ plus `0.060 mm` at $\varepsilon_r = 4.0$; `Core 1` and `Core 2` of `0.300 mm` at $\varepsilon_r = 3.8$; and center `Prepreg 2` of `0.500 mm` at $\varepsilon_r = 4.2$):

1. **Multi-ply series permittivity (`Prepreg 1` between `L1` and `L2`):**
   $$\varepsilon_{r,\text{PP1}} = \frac{0.060 + 0.060}{\dfrac{0.060}{3.6} + \dfrac{0.060}{4.0}} = \frac{0.120}{0.031667} = 3.7895$$
2. **Copper mid-plane elevations ($z \le 0$ downward):**
   - $z_{\text{mid}}(\text{L1}) = -0.0375\text{ mm}$, $z_{\text{mid}}(\text{L3}) = -0.5275\text{ mm}$, $z_{\text{mid}}(\text{L4}) = -1.0625\text{ mm}$, $z_{\text{mid}}(\text{L6}) = -1.5525\text{ mm}$.
   - Outer bottom faces: $z_{\text{bot}}(\text{L3}) = -0.545\text{ mm}$, $z_{\text{bot}}(\text{L4}) = -1.080\text{ mm}$, $z_{\text{bot}}(\text{L5}) = -1.415\text{ mm}$, $z_{\text{bot}}(\text{L6}) = -1.570\text{ mm}$.
3. **Via A (`L1 → L3` through-via with valid bottom backdrill `L6 → L5`):**
   - Mid-plane transit length: $L_{\text{tot}} = 0.5275 - 0.0375 = 0.4900\text{ mm}$.
   - Covered dielectrics (`PP1a`, `PP1b`, `Core 1`): $L_{\text{cov}} = 0.060 + 0.060 + 0.300 = 0.4200\text{ mm}$ ($L_{\text{uncov}} = 0.0700\text{ mm}$ across copper half-lands and `L2` antipad), and:
     $$S_{\text{cov}} = 0.060\sqrt{3.6} + 0.060\sqrt{4.0} + 0.300\sqrt{3.8} = 0.818650\text{ mm}$$
   - Local effective permittivity and True-Z transit delay:
     $$\varepsilon_{r,\text{local}} = \left(\frac{0.818650}{0.4200}\right)^2 = 3.7992, \qquad t_{\text{via},Z} = \frac{0.4900}{0.299\,792\,458}\cdot\frac{0.818650}{0.4200} = 3.1858\text{ ps}$$
   - Raw vs. residual bottom stub (outer copper faces): $L_{\text{stub,raw}} = 1.570 - 0.545 = 1.0250\text{ mm}$; applying backdrill `L6 → L5` stops at $z_{\text{bot}}(\text{L5}) = -1.415\text{ mm}$ (removing $0.155\text{ mm}$), leaving $L_{\text{stub,res}} = 1.415 - 0.545 = 0.8700\text{ mm}$ with $\varepsilon_{r,\text{eff,stub}} = 4.0477$:
     $$f_{\text{qtr}} = \frac{1000 \times 0.299\,792\,458}{4 \times 0.8700 \times \sqrt{4.0477}} = 42.82\text{ GHz}$$
   - Delay delta against unannotated Altium (`Via.PropagationDelay == 0`): $\Delta t = +3.1858\text{ ps}$ per via.
4. **Via B (`L1 → L4` through-via with conflicting bottom backdrill `L6 → L3`):**
   - Mid-plane transit: $L_{\text{tot}} = 1.0625 - 0.0375 = 1.0250\text{ mm}$, $t_{\text{via},Z} = 6.8505\text{ ps}$ ($\Delta t = +6.8505\text{ ps}$ vs. unannotated Altium).
   - Because the `L6 → L3` backdrill stop face $z_{\text{bot}}(\text{L3}) = -0.545\text{ mm}$ lies above the active signal face $z_{\text{bot}}(\text{L4}) = -1.080\text{ mm}$ by $0.535\text{ mm} > 1\text{ nm}$, the backdrill is rejected as a **cut conflict** (`cut_conflict = True`), leaving the full raw bottom stub $L_{\text{stub,raw}} = 1.570 - 1.080 = 0.4900\text{ mm}$ ($\varepsilon_{r,\text{eff,stub}} = 3.7992$, $f_{\text{qtr}} = 78.47\text{ GHz}$).

![Six-layer Z-stack via cross-section comparing valid backdrill versus cut conflict](../assets/images/zstack_timing/zstack_via_geometry.svg)

*Figure 4.1: Side-by-side Z-stack cross-section on the unified 6-layer $1.590\text{ mm}$ board ($z \le 0$ downward). Left (Via A, `L1 → L3`): mid-plane vertical transit $L_{\text{transit}} = 0.490\text{ mm}$ ($t_Z = 3.19\text{ ps}$) contrasted with outer-face raw stub $L_{\text{stub,raw}} = 1.025\text{ mm}$ and valid `L6 → L5` backdrilled residual stub $L_{\text{stub,res}} = 0.870\text{ mm}$ ($f_{\text{qtr}} = 42.8\text{ GHz}$). Right (Via B, `L1 → L4`): an `L6 → L3` backdrill crosses active `L4_bot` by $> 1\text{ nm}$, highlighting the red hatched Cut Conflict zone; the conflicting backdrill is rejected and flagged `CONFLICT` in `timing` while the raw $0.490\text{ mm}$ stub ($f_{\text{qtr}} = 78.5\text{ GHz}$) remains intact.*

---

## 5. Via Stubs, Backdrilling & Quarter-Wave Resonance Physics

### Active Copper Envelope & Backdrill Eligibility

For any plated via or through-hole pad barrel spanning `[drill_top, drill_bottom]`, let `connected` be the ordered list of copper layers physically touched by copper (tracks, arcs, pads, areas, or connected internal planes) on the barrel's net. The active outer-face envelope is:

$$z_{\text{active,top}} = \max_{c \in \text{connected}} z_{\text{top}}(c), \qquad z_{\text{active,bot}} = \min_{c \in \text{connected}} z_{\text{bottom}}(c)$$

Raw top and bottom stub lengths extend from the outer drill ends to the active faces:

$$L_{\text{top,raw}} = \frac{\max\bigl(z_{\text{top}}(\text{drill\_top}) - z_{\text{active,top}},\, 0\bigr)}{10^6}, \qquad L_{\text{bot,raw}} = \frac{\max\bigl(z_{\text{active,bot}} - z_{\text{bottom}}(\text{drill\_bot}),\, 0\bigr)}{10^6}$$

A declared backdrill drill pair is eligible to shorten a stub side when: (1) it is marked as a backdrill pair and is not inverted, (2) its substack filter is empty or contains the barrel's substack, (3) the barrel's drill end reaches the corresponding exterior board face (`top_copper` or `bottom_copper`) with a raw stub $> 10^{-6}\text{ mm}$, and (4) the rule/caller permits backdrilling on that face.

For each eligible backdrill pair, the engine resolves the stop copper layer's outer face ($z_{\text{top}}(\text{stop})$ for top-side backdrilling, $z_{\text{bottom}}(\text{stop})$ for bottom-side backdrilling):

- **Cut-conflict check (`> 1 nm`):** On the top side, $z_{\text{stop}} < z_{\text{active,top}} - 1\text{ nm}$ means the backdrill cuts through the active top signal layer; on the bottom side, $z_{\text{stop}} > z_{\text{active,bot}} + 1\text{ nm}$ means it cuts through the active bottom signal layer. Such pairs are recorded as cut conflicts and **never applied**.
- **Deepest-safe-stop selection:** Among all non-conflicting backdrill pairs on a stub side, the engine chooses the stop face closest to the active copper layer (minimizing residual stub length). `cut_conflict` is reported `True` on a side only when at least one candidate backdrill conflicted and **no** safe backdrill could be applied on that side.

> [!IMPORTANT]
> **`BackDrilling` DRC vs. `timing` Cut-Conflict Semantics:** `BackDrilling` DRC evaluates a barrel **only** when a valid, non-conflicting backdrill pass applies on at least one face whose raw stub meets or exceeds the rule's `MaxStubLength` limit (`raw_stub >= MaxStubLength`). Barrels with un-backdrilled raw stubs or rejected cut conflicts do **not** emit `BackDrilling` DRC violations—cut conflicts (`CONFLICT`) and un-backdrilled long stubs (`LONG`) are surfaced directly in `acr timing` / `x3 timing` and `analyze_timing(...)`.

### Open-Circuited Transmission-Line Stub Physics

An unused plated via barrel dangling below (or above) the active signal transition behaves as a **shunt open-circuited transmission line** of characteristic impedance $Z_{\text{stub}}$ and propagation constant $\beta = 2\pi f \sqrt{\varepsilon_{r,\text{eff,stub}}} / c_0$ connected in parallel with the through signal path [[1](#ref-1), [2](#ref-2), [10](#ref-10)]. A signal wave launched down the stub reflects with voltage reflection coefficient $\Gamma = +1$ at the open end. When the round-trip electrical path equals half a wavelength ($2 L_{\text{stub}} = \lambda/2$, i.e. $L_{\text{stub}} = \lambda/4$), the returning wave arrives $180^\circ$ out of phase with the incident wave at the stub junction, creating a **virtual short circuit** ($Z_{\text{in}} = -j Z_{\text{stub}} \cot(\beta L_{\text{stub}}) \to 0$) that reflects signal energy and punches a deep notch into the forward transmission coefficient $S_{21}$ [[2](#ref-2), [10](#ref-10)].

Using the stub's own integrated vertical delay $t_{\text{stub}}$ and effective permittivity $\varepsilon_{r,\text{eff,stub}} = (c_0\, t_{\text{stub}} / L_{\text{stub}})^2$ over the worst residual stub side ($L_{\text{stub}} = \max(L_{\text{top,res}}, L_{\text{bot,res}})$), the first quarter-wave resonance occurs at:

$$f_{\text{qtr}} = \frac{c_0}{4\,L_{\text{stub}}\sqrt{\varepsilon_{r,\text{eff,stub}}}} = \frac{1}{4\,t_{\text{stub}}}$$

In mixed engineering units ($L_{\text{stub}}$ in $\text{mm}$, $c_0$ in $\text{mm/ps}$, $t_{\text{stub}}$ in $\text{ps}$), multiplying by $1000$ converts directly to gigahertz:

$$f_{\text{qtr}}\,[\text{GHz}] = \frac{1000\,c_0\,[\text{mm/ps}]}{4\,L_{\text{stub}}\,[\text{mm}]\sqrt{\varepsilon_{r,\text{eff,stub}}}} = \frac{1000}{4\,t_{\text{stub}}\,[\text{ps}]}$$

When $L_{\text{stub}} \le 10^{-6}\text{ mm}$ (or $\varepsilon_{r,\text{eff,stub}} \le 0$), `stub_quarter_wave_ghz` is omitted (`None`). Higher-order short-circuit notches repeat at **odd harmonics** $f_n = (2n - 1)f_{\text{qtr}}$ ($f_{\text{qtr}}, 3f_{\text{qtr}}, 5f_{\text{qtr}}, \dots$), whereas **even harmonics** $2n f_{\text{qtr}}$ correspond to $\lambda/2$ open-circuit passbands where the lossless stub impedance returns to $\infty$ [[2](#ref-2)].

For an illustrative lossless shunt open stub of impedance $Z_{\text{stub}}$ across a matched line of impedance $Z_0$, the forward transmission magnitude is [[2](#ref-2)] (taking the identical algebraic form for a differential pair with $Z_0 \to Z_{\text{diff}}$ and $Z_{\text{stub}} \to Z_{\text{diff,stub}}$):

$$\lvert S_{21}(f) \rvert = \left[1 + \left(\frac{Z_0}{2 Z_{\text{stub}}}\tan(\beta L_{\text{stub}})\right)^2\right]^{-1/2}, \qquad \beta L_{\text{stub}} = \frac{\pi}{2}\frac{f}{f_{\text{qtr}}}$$

Three physical caveats govern real boards relative to this ideal formula [[7](#ref-7), [8](#ref-8), [10](#ref-10)]:

1. **Wide $-3\text{ dB}$ skirt below $f_{\text{qtr}}$:** Lowering $Z_{\text{stub}}$ (larger via pad diameter or tighter antipad clearance) increases $Z_0 / (2 Z_{\text{stub}})$ and pulls the $-3\text{ dB}$ insertion-loss roll-off and phase distortion far below $f_{\text{qtr}}$—typically requiring $f_{\text{qtr}} > 2\text{--}3\times$ the channel Nyquist frequency.
2. **Capacitive end-loading downward shift:** Real open-end fringing capacitance and unused via pads load the stub electrically, shifting physical resonance roughly **5–15% lower** than the ideal $f_{\text{qtr}}$ estimate [[10](#ref-10)].
3. **Finite notch depth:** Conductor skin loss, laminate dielectric loss tangent, and parallel-plane radiation damp the resonance, bounding physical notch depth to finite decibels (typically $-10$ to $-25\text{ dB}$) rather than $-\infty\text{ dB}$.

### Interface Nyquist Reference & Engine Thresholds

| High-Speed Interface | Line Rate / Signaling | Nyquist Frequency | Max Stub for $f_{\text{qtr}} \ge 2 f_{\text{Nyq}}$ ($\varepsilon_{\text{eff}} = 3.8$) | Practical Backdrill Guidance |
| --- | --- | ---: | ---: | --- |
| DDR5-6400 | 6.4 GT/s NRZ | 3.2 GHz | ~6.0 mm | Usually safe without backdrill on standard $1.6\text{ mm}$ boards |
| PCIe Gen3 / 10GBASE-KR | 8–10.3 Gbps NRZ | 4.0–5.2 GHz | ~3.7–4.8 mm | Watch thick ($> 2.5\text{ mm}$) backplanes |
| PCIe Gen4 | 16 GT/s NRZ | 8.0 GHz | ~2.40 mm | Backdrill shallow exits on thick ($> 2.0\text{ mm}$) stacks |
| 25G Ethernet / 56G PAM4 | 25.8 Gbps NRZ / 28 GBd PAM4 | 12.9–14.0 GHz | ~1.37–1.49 mm | Backdrill most shallow through-vias |
| PCIe Gen5 | 32 GT/s NRZ | 16.0 GHz | ~1.20 mm | Target residual stub $\le 0.25\text{--}0.35\text{ mm}$ ($10\text{--}14\text{ mil}$) |
| 112G PAM4 / PCIe Gen6 | 56 GBd PAM4 / 64 GT/s PAM4 | 28.0 / 16.0 GHz | ~0.69 / 1.20 mm | Aggressive backdrilling ($\le 0.15\text{--}0.25\text{ mm}$) or blind/HDI microvias |

**Exact CLI and DRC thresholds implemented in the engine:**

- **Display filter default:** `--min-stub-mm 0.0001` ($0.1\,\mu\text{m}$).
- **Numeric stub cell highlighting (`acr timing` / `x3 timing`):** $\le 10^{-4}\text{ mm}$ dim, $\ge 0.25\text{ mm}$ yellow, $\ge 0.50\text{ mm}$ bold red.
- **Stub-table status badges:** `CONFLICT` (bold red) when `cut_conflict` is true, `LONG` (bold yellow) when `worst_stub_mm >= 0.50 mm`, and `OK` (green) otherwise.
- **`BackDrilling` DRC default:** `MaxStubLength = 10 mil = 0.254 mm` when an enabled rule leaves its limit string blank.

![Quarter-wave via stub resonance frequency and illustrative lossless shunt-stub insertion loss](../assets/images/zstack_timing/via_stub_resonance.svg)

*Figure 5.1: Via-stub resonance physics computed from `quarter_wave_resonance_ghz` and the lossless shunt-stub transmission-line equation. Left (a): log-frequency quarter-wave resonance $f_{\text{qtr}}$ ($2\text{--}400\text{ GHz}$) vs. residual stub length $L_{\text{stub}} \in [0.1, 3.0]\text{ mm}$ for $\varepsilon_{\text{eff}} \in \{3.0, 3.8, 4.5\}$, overlaid with PCIe Gen4 ($8\text{ GHz}$), PCIe Gen5 / 56G PAM4 ($14\text{--}16\text{ GHz}$), and 112G PAM4 ($28\text{ GHz}$) Nyquist markers plus CLI `0.25 mm` and `0.50 mm` thresholds. Right (b): illustrative lossless shunt-stub insertion loss $\lvert S_{21}(f) \rvert$ ($Z_0 = 50\,\Omega$, $Z_{\text{stub}} = 35\,\Omega$, $\varepsilon_{\text{eff}} = 3.8$) over $0\text{--}50\text{ GHz}$ comparing an un-backdrilled $1.50\text{ mm}$ stub (deep notch at $25.6\text{ GHz}$), a $0.64\text{ mm}$ partial stub (whose $-3\text{ dB}$ skirt already intrudes above $35\text{ GHz}$ toward $f_{\text{qtr}} = 60.1\text{ GHz}$), and a $0.20\text{ mm}$ backdrilled stub ($f_{\text{qtr}} = 192\text{ GHz}$, flat across the entire band) [[2](#ref-2), [10](#ref-10)].*

---

## 6. xSignal Graph Topology, Copper Trimming & Path Extraction

Extracting accurate signal flight times from raw PCB artwork requires turning disconnected copper primitives—tracks, circular arcs, pads, vias, fills, regions, and internal planes—into trimmed point-to-point electrical paths.

### Primitive Filtering & 3-Tier Per-Net 3D Dijkstra Graph

When indexing a board's copper primitives per net, the engine explicitly excludes non-signal and non-electrical objects:

- Keepout tracks, arcs, fills, and regions (`is_keepout`),
- Teardrop primitives (flagged in Altium's primitive flags),
- Non-copper regions (only `PcbRegionKind.COPPER` outlines with $\ge 3$ vertices are indexed), and
- Backdrill-type via records (`drill_layer_pair_type == 2`).

Internal split planes (`PLANE1NETNAME..PLANE16NETNAME`) participate in vertical barrel connectivity for vias and plated through-hole pads whenever the plane's net matches and the pad/via's plane connection style is not `NoConnect` (`style != 2`).

Within each net, the engine builds a weighted 3D graph whose nodes are `(track, arc, pad-on-layer, via-on-layer, copper area)` weighted by planar segment delay (`length_mm * slowness_ps_per_mm`) and precomputed layer-pair vertical barrel delay, and runs **Dijkstra's shortest-path algorithm** [[11](#ref-11)] across up to **three progressive connectivity tiers** (stopping at the first tier that connects the endpoint pads):

1. **`strict` tier:** Uses exact center-to-center and pad/via body touch checks with general touch tolerance **`5 µm` (`0.005 mm`)** and track-to-via touch tolerance **`0.1 µm` (`1e-4 mm`)** (`dist <= r_via + w_track/2 + 0.1 µm`). Track-to-track edges allow copper-width overlap (`(w_a + w_b)/2 + 5 µm`) in all three tiers so T-junctions and mitered overlaps connect reliably, while `strict` filters off-center pad/via linear touches to the closest entering trace (`<= best_d + 5 µm`) to avoid shortcutting across adjacent neck-downs.
2. **`relaxed_pv` tier:** Relaxes the closest-touch pad/via filter while keeping strict arc-track and arc-arc centerline touch rules (`5 µm`), recovering routes that enter rectangular pads tangentially near a corner.
3. **`fallback` tier:** Relaxes **arc-to-track and arc-to-arc** touch thresholds to include copper half-widths (`(w_a + w_b)/2 + 5 µm`) and adds a **`+100 ps` edge penalty** to every edge that only exists under copper-width relaxation, so true centerline paths always beat width-bridged detours.

### Copper Trimming, Pad-Body Clipping & Area Bridge Collapse

Raw CAD track segments frequently overshoot pad centers or cross at T-junctions. After Dijkstra returns a node chain, the path extractor converts it into exact physical steps:

- **Track and arc trimming:** Every interior track or arc is trimmed between its exact entry and exit contact parameters $(t_{\text{in}}, t_{\text{out}})$ along the segment or circular arc.
- **Pad-only body clipping:** When a track enters a **pad** off-center, its centerline is clipped analytically against the pad's copper boundary—an **ellipse** for round pads (using bottom or mid pad shape on non-simple single-layer pads, falling back to the top shape) or a **rotated box** for rectangular/oblong pads—and bridged cleanly from the exit boundary point to the pad center (`d > 5 µm`). **Vias are never body-clipped** during trimming; tracks always project directly to the via center so via-centered fanouts are not double-trimmed.
- **Copper fill & region area bridge collapse:** Consecutive copper fills or polygon regions traversed on one layer collapse into a single Euclidean planar bridge step from the incoming primitive's entry anchor to the outgoing primitive's exit anchor, evaluated at the layer's local slowness (using the adjacent track/arc width, or `0.127 mm` = `5 mil` default).
- **Direct pad-to-pad, pad-to-via, and via-to-via links:** Same-layer direct pad-pad, pad-via, or via-via contacts (`d > 5 µm`) emit a planar transition bridge marked zero-delay in Altium compatibility mode, contributing Euclidean length in both modes, `d * s` in True-Z delay, and `0.0 ps` in Altium delay ([AOD-092](altium_output_differences.md#aod-092)).

### Multi-Hop xSignal Chains & Signal Path Policy

An Altium `xSignal` (`PINPAIR*`) defines an ordered pin chain spanning one or more nets connected through series passive components (`C`, `R`, `L`, `FB`, dampers)—for example `U1-A1 → C1-1 → C1-2 → J1-1`. Adjacent pins on the same net run a 3D Dijkstra hop; adjacent pins on different nets that share a component designator (`C1-1 → C1-2`) record `C1` as a series passive bridge; any unresolved pin, broken copper hop, or disjoint cross-net hop marks the xSignal incomplete. Across all hops of one xSignal, visited tracks (`record_index`), arcs (`record_index`), and normalized (undirected) barrel transitions `(kind, record_index, lo_layer, hi_layer)` are deduplicated so shared stubs or revisited segments are never double-counted.

| Signal Topology | Copper Extraction Policy | Package Length (`PinPackageLength`) & Delay (`PropagationDelay`) | Incomplete / Unrouted Behavior |
| --- | --- | --- | --- |
| **Multi-hop `xSignal` (complete)** | Ordered per-net 3-tier Dijkstra hops across series passives with trimming & primitive/barrel deduplication | Summed once across start pin, end pin, and series passive pins; **delay is never synthesized from length** | — |
| **Broken / incomplete `xSignal`** | Any unresolved pin, missing hop, or disjoint hop triggers the **zero-out policy** | Zeroed (`0.0 mm`, `0.0 ps`) with `complete_route = False` and explicit diagnostic messages | Reported as `PARTIAL` with zero totals |
| **2-pad standalone net (traced)** | Single-hop 3-tier Dijkstra shortest path between the two unique pads | Both pads' `PinPackageLength` and `PropagationDelay` included | Falls back to full copper sum if untraceable |
| **Multi-drop standalone net ($\ne 2$ pads)** | Full sum of all tracks, arcs, and vias on the net (untrimmed) | Includes pad `PropagationDelay` only; **omits `PinPackageLength`** | `complete_route = True` if any tracks, arcs, or vias exist |

![Multi-hop xSignal chain topology and delay budget comparison across timing modes](../assets/images/zstack_timing/xsignal_topology_and_modes.svg)

*Figure 6.1: Multi-hop xSignal topology and `AOD-092` delay-budget accounting on the unified 6-layer $1.590\text{ mm}$ stackup. Top (a): 2-hop xSignal chain `U1 BGA (Pin A1, 7.40 ps pkg) → L1 (5 mm) → Via 1 (L1→L4 partial) → L4 (18 mm) → Via 2 (L4→L1 partial) → Series C1 → L1 (6 mm) → Via 3 (L1→L6 full) → L6 (4 mm) → J1 Connector`. Bottom (b): exact flight-time budget bars comparing `True-Z` ($235.04\text{ ps}$, $+23.74\text{ ps}$ via Z-delay), unannotated `Altium` ($211.30\text{ ps}$, $0.00\text{ ps}$ via delay), and `Altium` after `--back-annotate-vias` ($230.61\text{ ps}$: full-depth Via 3 matches 1:1 at $10.04\text{ ps}$, while partial-depth Vias 1 & 2 scale by $1.025 / 1.515 = 0.677$ to $4.63\text{ ps}$ each vs. $6.85\text{ ps}$ True-Z).*

---

## 7. Skew Aggregation, Differential Pairs & Timing DRC

### Flight-Time, Length & Skew Equations

For every analyzed xSignal or standalone net, the engine reports both True-Z and Altium-compatible totals side by side:

$$L_{\text{total,True-Z}} = L_{\text{planar}} + L_{\text{via},Z} + L_{\text{pkg}}, \qquad t_{\text{total,True-Z}} = t_{\text{planar}} + t_{\text{via},Z} + t_{\text{pkg}}$$

$$L_{\text{total,Altium}} = L_{\text{planar}} + L_{\text{via,Alt}} + L_{\text{pkg}}, \qquad t_{\text{total,Altium}} = \left(t_{\text{planar}} - t_{\text{bridge,0}}\right) + t_{\text{via,Alt}} + t_{\text{pkg}}$$

$$\Delta t = t_{\text{total,True-Z}} - t_{\text{total,Altium}}$$

where $t_{\text{bridge,0}}$ is the True-Z delay of direct same-layer pad-to-pad / pad-to-via / via-to-via transition bridges (zeroed in Altium delay mode).

- **Class skew (`xSignal` classes and net classes):** Across all non-super-class members $m \in \mathcal{C}$, $\text{Skew}_{\mathcal{C}} = \max_{m} t_m - \min_{m} t_m$ (computed independently for True-Z and Altium modes) alongside $\Delta L_{\mathcal{C}} = \max_m L_m - \min_m L_m$.
- **Differential intra-pair skew:** For every declared differential pair $(P, N)$, $\text{Skew}_{\text{diff}} = \lvert t_P - t_N \rvert$ and $\Delta L_{\text{diff}} = \lvert L_P - L_N \rvert$, marked `complete = True` only when both legs have complete routes.

### Defaults & Mode Matrix

| Surface | Default `--via-mode` | Available `--velocity-source` Values | Units Evaluated |
| --- | --- | --- | --- |
| `acr timing` / `analyze_timing` (Python) | `true-z` (`ViaTimingMode.TRUE_Z`) | `auto` (default), `profile`, `analytic` | Always computes both length (mm) and delay (ps) in both modes |
| `x3 timing` (Native) | `true-z` | `auto` (default), `profile`, `analytic`, **`field-solver`** | Always computes both length (mm) and delay (ps) in both modes |
| `acr drc` / `run_drc` (Python) | `altium` (`ViaTimingMode.ALTIUM`) | `auto` (default), `profile`, `analytic` | Per rule: delay (`USEDELAYUNITS=TRUE`) or length (`FALSE`) |
| `x3 drc` (Native) | `altium` | `auto` (default), `profile`, `analytic`, **`field-solver`** | Per rule: delay (`USEDELAYUNITS=TRUE`) or length (`FALSE`) |

DRC defaults to `--via-mode altium` so out-of-the-box batch DRC matches Altium Designer 26's native `Length` and `MatchedLengths` results; pass `--via-mode true-z` to enforce physical layer-to-layer Z-axis via timing in DRC.

### Timing & Backdrilling DRC Evaluators

1. **`Length` DRC:** Resolves the highest-priority winning rule per xSignal (evaluating xSignals with non-zero planar or package length) and per routed net (nets matching an enabled `SupplyNets` rule evaluate to `0.0`). Compares measured delay against `[MinimumDelay, MaximumDelay]` (epsilon $10^{-6}\text{ ps}$) when `UseDelayUnits = True`, or measured length against `[MinimumLength, MaximumLength]` (epsilon `tolerance_nm`, default `100 nm`) when `UseDelayUnits = False`.
2. **`MatchedLengths` DRC:** Evaluates each enabled rule independently in one of two modes selected by `CheckNetsInDiffPair` (with legacy `WITHINDIFFPAIR` fallback):
   - **Within-differential-pair mode (`CheckNetsInDiffPair = True`):** For each declared differential pair, checks whether dominant xSignals matched by this rule exist for both `P` and `N` nets; if so, compares the two xSignals directly. Otherwise, if the pair or either net matches the rule scope, compares the `P` and `N` nets directly (treating supply or unrouted nets as `0.0`). Emits a violation whenever $\lvert v_P - v_N \rvert > \text{tol} + \varepsilon$.
   - **Group matching mode (`CheckNetsInDiffPair = False`):** Evaluates three distinct pools:
     1. **xSignal pool:** All matching xSignals compared against the named `TargetSourceName` xSignal (ignoring `"Not Defined"`), or against the longest matching xSignal when unset.
     2. **Differential-pair pool:** All matching differential pairs represented by their P/N mean $\tfrac{1}{2}(v_P + v_N)$ compared against the longest matching pair.
     3. **Net pool:** All matching board nets (with supply and unrouted nets evaluated as `0.0`), comparing each net against the longest matching net **excluding its own differential-pair partner** so intra-pair skew is never misreported by a group rule.
3. **`BackDrilling` DRC:** Runs only when the board declares at least one backdrill drill pair. Resolves the winning rule per net for vias and for plated through-hole pads, honors `UseTopBackdrill` / `UseBottomBackdrill`, applies valid non-conflicting backdrills, and emits a violation when at least one face had an eligible backdrill with raw stub $\ge \text{MaxStubLength}$ and the residual stub exceeds $\text{MaxStubLength} + \text{tolerance\_nm}$ (default `MaxStubLength = 10 mil = 0.254 mm`).

---

## 8. Limitations, Uncertainty Budgets & Escalation to 3D Full-Wave EM

Engineers relying on 3D Z-stack timing for high-speed channel sign-off should account for six explicit modeling boundaries:

1. **1D vertical quasi-TEM vs. 3D via parasitics:** The vertical transit model integrates 1D propagation time through the dielectric stack. It does not model 3D via barrel self-inductance (Goldfarb & Pucel [[13](#ref-13)]), via-pad-to-plane antipad capacitance, return-via loop inductance, or BGA launch discontinuities [[7](#ref-7), [8](#ref-8), [9](#ref-9)]. At high edge rates, excess via pad capacitance adds localized lumped delay ($t_{\text{pad}} \approx \tfrac{1}{2} Z_0 C_{\text{pad}}$) on the order of $1\text{--}4\text{ ps}$ per launch.
2. **Copper-ply thickness approximation inside via spans:** Assigning uncovered vertical copper-land thickness $L_{\text{uncov}}$ the local slowness-averaged permittivity $\varepsilon_{r,\text{local}}$ is accurate for standard thin planes ($0.5\text{--}1\text{ oz}$) with standard antipads, but heavy inner copper ($2\text{--}4\text{ oz}$) or oversized plane cutouts alter the local effective impedance and delay around the antipad.
3. **Analytic vs. 2D quasi-TEM field-solver velocity differences:** Closed-form microstrip and stripline equations can differ by sub-100 fs to a few picoseconds per centimetre from full 2D electrostatics on thick etched copper, tightly coupled coated differential pairs, or coplanar waveguide pours. On borderline `MatchedLengths` rules, pass `x3 timing --velocity-source field-solver` or `x3 drc --velocity-source field-solver` to evaluate exact 2D quasi-TEM delay [[1](#ref-1), [5](#ref-5)].
4. **Mechanical backdrill depth tolerance:** Residual stubs are reported from nominal CAD stop-layer outer faces. Real controlled-depth mechanical backdrilling carries a fabrication depth tolerance of roughly $\pm 2\text{--}4\text{ mil}$ ($\pm 50\text{--}100\,\mu\text{m}$) plus drill-tip cone clearance—budget at least $+0.10\text{--}0.15\text{ mm}$ of physical stub margin above nominal `residual_*_stub_mm` when checking $f_{\text{qtr}}$ against high-GHz Nyquist bands [[8](#ref-8)].
5. **Glass-weave fiber skew & causal dielectric dispersion:** Planar slowness uses a uniform single-frequency permittivity per layer. It does not model intra-pair skew caused by one trace running over an E-glass yarn bundle while its mate runs over resin pockets (fiber-weave effect [[8](#ref-8)], mitigated by rotated glass or $10^\circ$ zig-zag routing), nor wideband causal permittivity roll-off across frequency (Djordjevic–Sarkar dispersion [[14](#ref-14)], modeled in the [2D impedance field solver](impedance_solver.md)).
6. **Provisional spans, multi-drop nets & 3D EM escalation criteria:** Multi-drop standalone nets ($\ne 2$ pads) sum all net copper rather than extracting per-branch point-to-point paths (define explicit `xSignals` for multi-drop fly-by DDR topologies), and legacy 1-byte `Mid31+` vias report `provisional_span = True`. **Escalate to a 3D full-wave EM solver** (HFSS, CST, or Clarity) whenever analyzing $> 10\text{--}15\text{ GHz}$ SerDes/PCIe Gen5–6 via launches, resonant stub S-parameters ($S_{21}, S_{11}, S_{cd21}$), dense BGA pin-field crosstalk, or return-via stitching optimization [[7](#ref-7), [9](#ref-9), [10](#ref-10)].

---

## 9. References

<a id="ref-1"></a>
**[1] C. R. Paul**, *Analysis of Multiconductor Transmission Lines*, 2nd ed., Wiley-IEEE Press, 2008. (Quasi-TEM transmission-line theory, phase velocity, slowness, and multiconductor modal propagation.)

<a id="ref-2"></a>
**[2] D. M. Pozar**, *Microwave Engineering*, 4th ed., John Wiley & Sons, 2012 (Ch. 2 & Tables 4.1–4.2). (Open-circuited quarter-wave transmission-line stub input impedance, odd/even harmonic resonance, and shunt-stub $S_{21}$ insertion loss.)

<a id="ref-3"></a>
**[3] E. O. Hammerstad**, "Equations for Microstrip Circuit Design," *Proc. 5th European Microwave Conference*, Hamburg, pp. 268–272, Sept. 1975; **E. O. Hammerstad & F. Bekkadal**, *Microstrip Handbook*, ELAB Report STF44 A74169, Norwegian Institute of Technology, 1975. (Closed-form bare microstrip effective permittivity and strip-thickness correction used in the timing engine; contrast with **E. Hammerstad & Ø. Jensen**, "Accurate Models for Microstrip Computer-Aided Design," *IEEE MTT-S International Microwave Symposium Digest*, pp. 407–409, May 1980, used in the 2D impedance solver's analytic cross-check.)

<a id="ref-4"></a>
**[4] I. J. Bahl & R. Garg**, "Simple and Accurate Formulas for a Microstrip with Finite Strip Thickness," *Proceedings of the IEEE*, vol. 65, no. 11, pp. 1611–1612, Nov. 1977. (Finite copper-thickness permittivity reduction term $\Delta\varepsilon_t = (\varepsilon_r - 1)(t/h) / (4.6\sqrt{w/h})$.)

<a id="ref-5"></a>
**[5] B. C. Wadell**, *Transmission Line Design Handbook*, Artech House, 1991. (Symmetric and dual-dielectric asymmetric stripline and coated/coupled microstrip design equations.)

<a id="ref-6"></a>
**[6] IPC-2141A**, *Design Guide for High-Speed Controlled Impedance Circuit Boards*, IPC, 2004. (Legacy status noted; source of the fallback FR-4 outer microstrip approximation $\varepsilon_{\text{eff}} = 0.475\varepsilon_r + 0.67$.)

<a id="ref-7"></a>
**[7] E. Bogatin**, *Signal and Power Integrity — Simplified*, 3rd ed., Prentice Hall, 2018. (PCB propagation delay budgeting, via-transition parasitics, return-path inductance, and practical backdrill engineering rules.)

<a id="ref-8"></a>
**[8] S. H. Hall & H. L. Heck**, *Advanced Signal Integrity for High-Speed Digital Designs*, Wiley-IEEE Press, 2009. (Multi-layer skew budgets, glass-weave fiber-effect skew, backdrill manufacturing tolerances, and high-speed channel margins.)

<a id="ref-9"></a>
**[9] H. W. Johnson & M. Graham**, *High-Speed Digital Design: A Handbook of Black Magic*, Prentice Hall, 1993 (Ch. 7, lumped via parasitics); *High-Speed Signal Propagation: Advanced Black Magic*, Prentice Hall, 2003. (High-gigahertz via stub resonance, launch discontinuities, and broadband interconnect dispersion.)

<a id="ref-10"></a>
**[10] T. Kushta, K. Narita, T. Kaneko, T. Saeki & H. Tohya**, "Resonance Stub Effect in a Transition From a Through Via Hole to a Stripline in Multilayer PCBs," *IEEE Microwave and Wireless Components Letters*, vol. 13, no. 5, pp. 169–171, May 2003. (Physics and full-wave verification of quarter-wave via-stub notches and capacitive end-loading shifts in multilayer PCBs.)

<a id="ref-11"></a>
**[11] E. W. Dijkstra**, "A Note on Two Problems in Connexion with Graphs," *Numerische Mathematik*, vol. 1, pp. 269–271, 1959. (Shortest-path graph search used for per-net 3D copper route extraction.)

<a id="ref-12"></a>
**[12] BIPM**, *The International System of Units (SI)*, 9th ed., Bureau International des Poids et Mesures, Sèvres, France, 2019. (Exact definition of the speed of light in vacuum, $c_0 = 299\,792\,458\text{ m/s} = 0.299\,792\,458\text{ mm/ps}$.)

<a id="ref-13"></a>
**[13] M. E. Goldfarb & R. A. Pucel**, "Modeling Via Hole Grounds in Microstrip," *IEEE Microwave and Guided Wave Letters*, vol. 1, no. 6, pp. 135–137, June 1991. (Analytical cylindrical via-barrel self-inductance model establishing the boundary between 1D Z-delay and 3D via inductance.)

<a id="ref-14"></a>
**[14] A. R. Djordjevic, R. M. Biljic, V. D. Likar-Smiljanic & T. K. Sarkar**, "Wideband Frequency-Domain Characterization of FR-4 and Time-Domain Causality," *IEEE Transactions on Electromagnetic Compatibility*, vol. 43, no. 4, pp. 662–667, Nov. 2001. (Wideband causal dielectric permittivity dispersion model for FR-4 and high-speed laminates.)

---

## Using the 3D Z-Stack Timing Engine

- **Timing CLI Reference:** [`acr timing` / `x3 timing`](cli/commands/timing.md) covers inventory listing (`--list`), xSignal/class/net/diff-pair selectors, `--via-mode true-z|altium|compare`, `--velocity-source`, stub filtering (`--stubs-only`, `--min-stub-mm`), JSON export (`timing.cli.a0`), and `--back-annotate-vias`.
- **DRC CLI Reference:** [`acr drc` / `x3 drc`](cli/commands/drc.md) covers `Length`, `MatchedLengths`, and `BackDrilling` batch DRC with `--via-mode` and native `--velocity-source field-solver`.
- **DRC & Polygon Repour Guide:** [PCB DRC, 3D Z-Stack Timing & Semantic Polygon Repour](drc_and_pour.md) summarizes Python quick-starts, all 15 built-in DRC evaluators, and sign-off/tapeout guidance.
- **2D Field Solver Deep Dive:** [Impedance Field Solver Deep Dive](impedance_solver.md) documents the 2D quasi-TEM finite-volume solver behind `x3 impedance` and `--velocity-source field-solver`.
- **Altium Compatibility Divergence:** [AOD-092](altium_output_differences.md#aod-092) documents the exact behavior difference between Altium Designer 26's delay-unit / length-unit via accounting and True-Z physics.
- **Runnable 10-Layer Example:** [`pcbdoc_xsignals_zstack_timing`](../examples/pcbdoc_xsignals_zstack_timing/README.md) builds a complete 10-layer Megtron-6 / FR-408HR SerDes `.PcbDoc` from scratch, compares Altium vs. True-Z skew and backdrill DRC, and demonstrates `--back-annotate-vias`.
