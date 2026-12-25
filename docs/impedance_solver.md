# Impedance Field Solver Deep Dive

This reference documents the offline 2D quasi-TEM field solver behind [`x3 impedance`](cli/commands/impedance.md) and `--velocity-source field-solver` in [`x3 timing`](cli/commands/timing.md) and [`x3 drc`](cli/commands/drc.md).

<!-- BEGIN:SOLVER_DEEP_DIVE -->
## 1. Introduction

Modern high-speed PCB links—DDR, PCIe, USB, MIPI, SerDes, and RF interconnects—depend on controlled characteristic impedance and predictable propagation delay across heterogeneous stackups with etched trapezoidal copper, conformal solder mask, coplanar ground pours, slotted reference planes, rough copper foils, and frequency-dependent laminates. Closed-form textbook approximations degrade quickly once copper thickness, etch undercut, solder mask, coplanar pours, or asymmetric multi-dielectric stacks are present. Conversely, full-wave 3D finite-element or boundary-element solvers take minutes per geometry and require heavy meshing infrastructure.

This solver bridges closed-form transmission-line approximations and 3D full-wave electromagnetic simulation: a **deterministic 2D quasi-TEM finite-volume field solver** that solves a single trace or an edge-coupled differential pair in milliseconds. The chapters below document the exact physical model, graded mesh generation, Shortley-Weller cut-cell finite-volume discretization, MIC(0)-preconditioned linear solver, complementary-energy capacitance bounds, conductor and dielectric loss physics, inverse synthesis algorithm, board-level trace slicing, validation results, uncertainty budgets, and primary references.

### What the Solver Computes

For any valid 2D cross-section at solve frequency $f$, the solver computes per-unit-length transmission-line parameters:

| Parameter | Symbol | Single-Ended Meaning | Differential Pair Meaning |
| --- | --- | --- | --- |
| Characteristic impedance | $\lvert Z_c \rvert$ | Magnitude of complex $Z_c$ ($\Omega$) | Differential impedance $Z_{\text{diff}} = 2 Z_{\text{odd}}$ ($\Omega$) |
| Modal impedances | $Z_{\text{odd}}, Z_{\text{even}}, Z_{\text{cm}}$ | Not applicable | Odd, even, and common-mode $Z_{\text{cm}} = Z_{\text{even}} / 2$ ($\Omega$) |
| Series inductance | $L$ | External plus internal copper inductance (H/m) | Differential $L_{\text{diff}} = 2 L_{\text{odd}}$ (H/m) |
| Shunt capacitance | $C$ | Trace-to-return capacitance (F/m) | Differential $C_{\text{diff}} = C_{\text{odd}} / 2$ (plus $C_{\text{odd}}, C_{\text{even}}$) |
| Series resistance | $R$ | Frequency- and roughness-dependent resistance ($\Omega$/m) | Differential $R_{\text{diff}} = 2 R_{\text{odd}}$ ($\Omega$/m) |
| Shunt conductance | $G$ | Dielectric loss conductance $\omega C \tan\delta_{\text{eff}}$ (S/m) | Differential $G_{\text{diff}} = G_{\text{odd}} / 2$ (S/m) |
| Propagation delay & velocity | $t_{\text{pd}}, v_p$ | Signal phase delay $\beta / \omega$ (s/m) and $v_p = 1 / t_{\text{pd}}$ (m/s) | Differential-mode $t_{\text{pd}}$ and $v_p$ |
| Effective permittivity | $\varepsilon_{\text{eff}}$ | Propagation-based $(t_{\text{pd}} c_0)^2$ | Differential-mode $(t_{\text{pd}} c_0)^2$ (plus even-mode $\varepsilon_{\text{eff,even}}$) |
| Attenuation | $\alpha, \alpha_c, \alpha_d$ | Total, conductor, and dielectric attenuation (Np/m and dB/m) | Mode-invariant (identical to odd-mode $\alpha$) |

In addition to forward solving, the solver supports **inverse synthesis** (finding the trace width or pair gap that hits a target impedance within user bounds), **multi-frequency sweeps** reusing the frequency-independent vacuum field, and **2D potential and electric-field exports** for cross-section visualization. Board-level **along-trace cross-section slicing** ([Section 9](#9-inverse-synthesis-along-trace-board-slicing)) composes repeated 2D solves along routed copper to report impedance profiles $Z_0(s)$, return-path discontinuities, and cumulative routed-trace parasitic capacitance $C_{\text{total}}$ in picofarads—clearly separated from per-unit-length 2D line parameters.

### Built-In Analytic Cross-Check Models

To provide an independent, textbook-traceable cross-check against the field solver in the lossless high-frequency limit (bare rectangular copper with negligible internal inductance), the solver also implements classic closed-form transmission-line equations:

- **Microstrip (Hammerstad & Jensen, 1980 [[10](#ref-10)]):** Thickness-corrected effective width in air and laminate (where $u = w/h$), effective permittivity $\varepsilon_{\text{eff}}(u, \varepsilon_r)$, and free-space impedance $Z_0(u)$.
- **Stripline (Wheeler, 1978 [[16](#ref-16)]):** Centered thick-strip stripline impedance with corner-widening correction; for unequal upper and lower dielectric heights $h_1, h_2$, the two centered solutions are combined via their harmonic mean $Z = 2 Z_1 Z_2 / (Z_1 + Z_2)$, accurate to a few percent.
- **Edge-coupled pairs:** Standard exponential coupling approximations for microstrip ($Z_{\text{diff}} \approx 2 Z_0 [1 - 0.48 \exp(-0.96\, g / h)]$) and centered stripline ($Z_{\text{diff}} \approx 2 Z_0 [1 - 0.347 \exp(-2.9\, g / b)]$, with edge-to-edge gap $g$, dielectric height $h$, and plane-to-plane spacing $b$) [[15](#ref-15)].

On thin bare microstrips ($\varepsilon_r \in [1, 10]$) the 2D field solver agrees with Hammerstad-Jensen within $0.7\%$ in impedance and $1.2\%$ in $\varepsilon_{\text{eff}}$; on centered striplines it agrees with Wheeler within $1.0\%$ in impedance and $10^{-3}\%$ in $\varepsilon_{\text{eff}}$.

### Mesh Presets & Performance

Three mesh-density presets trade solve time against discretization fidelity:

| Preset | Finest Cell / Smallest Feature | Cell Growth Rate | Typical Runtime per Line | Max Drift vs. `HighAccuracy` (Z & Delay) |
| --- | --- | --- | --- | --- |
| `Fast` | $1 / 8$ | $0.50$ | ~0.3 ms | $< 0.45\%$ |
| `Standard` (default) | $1 / 16$ | $0.30$ | ~1.3 ms | $< 0.25\%$ |
| `HighAccuracy` | $1 / 40$ | $0.20$ | ~5.0 ms | Reference baseline |

`Standard` is the default for interactive analysis and synthesis; `Fast` is intended for bulk board-wide timing extraction and dense trace slicing.

---

## 2. Physical Geometry & Boundary Conditions

Before meshing begins, the physical PCB stackup and trace cross-section are mapped onto a normalized 2D electrostatic domain with well-defined dielectric interfaces, conductor walls, symmetry reduction, and far-field boundaries.

### Stackup Plies, Dielectric Fill & Etched Trapezoids

A cross-section is described from the top of the board to the bottom as an ordered sequence of horizontal plies:

- **Dielectric plies** (core, prepreg, coverlay) carry a relative permittivity $\varepsilon_r \ge 1$, a loss tangent $0 \le \tan\delta < 1$, and a datasheet measurement reference frequency $f_{\text{ref}}$.
- **Copper and reference-plane plies** carry a finished thickness $t$ and a fill orientation (`above` or `below`) specifying which neighboring dielectric fills the space between copper features on that ply. Dielectric plies retain their full nominal thickness either way. Any copper or plane ply that is neither the driven signal layer nor an active reference plane is treated as dielectric fill—accurately modeling skipped routing layers.
- **Solder-mask plies** mark the exterior edge of the board and are skipped in the vertical dielectric stack when a conformal coating profile is supplied. Placing a solder-mask ply *between* the signal layer and a reference plane is explicitly refused because its nominal thickness does not represent a structural dielectric spacer.

All geometric dimensions must lie within $[1\text{ nm}, 10\text{ m}]$. Drawn trace width $w$ and differential edge-to-edge gap $g$ are defined at the **wide face** of the trace. When trapezoidal etching is enabled with etch factor $E_f > 0$, each side wall is undercut by:

$$u_{\text{etch}} = \frac{t}{E_f}$$

leaving a narrow face width of $w - 2 u_{\text{etch}}$. Forward solves require the narrow face to stay at least $10^{-3}\,t$ wide. The wide face can be placed either at the lower face (a common convention in synthetic benchmark fixtures) or on the **bonded face** facing the laminate away from the fill dielectric—which matches physical acid etching on both top and bottom outer layers and is preferred for real PCB stackups.

### Upright Orientation

If a cross-section has only an upper reference plane and no lower reference plane (for example, a bottom-layer microstrip referencing an internal plane above it), the solver reflects the entire stack vertically before meshing so that the single reference plane always forms the bottom datum $z = 0$ and open air always points upward. Copper fill orientations and wide-face flags are flipped correspondingly. This guarantees bit-identical impedance, delay, and loss for mirrored top and bottom lines. When 2D field grids are exported for plotting, the vertical coordinates and row arrays are reflected back so $z = 0$ always corresponds to the physical bottom of the modeled section.

### Symmetry Reduction, Domain Extents & Boundary Conditions

When a cross-section is mirror-symmetric about $x = 0$—equal left and right coplanar ground clearances (or no coplanar ground) and centered (or absent) reference-plane slots—only the right half $x \ge 0$ is meshed and solved (`is_half = true`), halving unknown count and runtime. Any asymmetric slot, unequal coplanar clearance, or one-sided coplanar ground automatically switches to a full-width domain.

Outer domain walls are placed far enough away that artificial enclosure capacitance and inductance errors are negligible:

- **Open-side reach & vertical air headroom:** For open microstrip or slotted-plane topologies, both the lateral reach beyond the outer trace edge $x_{\text{outer}}$ ($w/2$ single-ended, $g/2 + w$ differential) and the vertical open-air headroom are set to at least:
  $$R_{\text{open}} = \max(120\,H,\; 40\,x_{\text{outer}})$$
  where $H$ is the dielectric distance from the signal ply to the reference plane. Because open-enclosure inductance error decays as $1/R_{\text{open}}^2$, a $120 H$ boundary keeps enclosure inductance error below $0.02\%$, while graded meshing makes the wide air region computationally inexpensive.
- **Dual solid-plane reach:** When solid (unslotted) reference planes enclose the signal ply both above and below with total plane-to-plane spacing $b = H_{\text{below}} + t + H_{\text{above}}$, evanescent fields decay exponentially as $\exp(-\pi x / b)$, so a lateral reach of:
  $$R_{\text{strip}} = \max(6\,b,\; 3\,W_{\text{total}})$$
  where $W_{\text{total}} = 2 x_{\text{outer}}$, is sufficient. If either plane contains a void, the solver reverts to $R_{\text{open}}$.
- **Coplanar and slot reach floors:** Lateral reach is further floored by $4 c_{\max}$ (where $c_{\max}$ is the largest finite coplanar clearance) and $3 x_{\text{slot},\max}$ (where $x_{\text{slot},\max} = \max(\lvert x_{\text{left}}\rvert, \lvert x_{\text{right}}\rvert)$ across active slots); vertical open-air headroom is likewise floored by $3 x_{\text{slot},\max}$.

The electrostatic boundary conditions on the computational box [[3](#ref-3)] are:

| Boundary | Condition | Physical Meaning |
| --- | --- | --- |
| Bottom lid ($z = 0$) & Top lid ($z = z_{\max}$) | Dirichlet $\phi = 0$ | Solid reference plane when present; far-field ground boundary when open air (open-air lids are excluded from conductor loss) |
| Outer left & right walls | Homogeneous Neumann $\partial\phi/\partial x = 0$ | Open lateral boundary (zero normal electric flux) |
| Symmetry plane $x = 0$ (half model, odd mode) | Dirichlet $\phi = 0$ | Perfect electric wall (antisymmetric $+1\text{ V} / -1\text{ V}$ pair) |
| Symmetry plane $x = 0$ (half model, common/even mode) | Homogeneous Neumann $\partial\phi/\partial x = 0$ | Perfect magnetic wall (single-ended or $+1\text{ V} / +1\text{ V}$ pair) |

![Odd-mode and even-mode electrostatic fields and equipotentials for an edge-coupled differential microstrip pair](../assets/images/impedance_solver/diff_pair_modes.svg)

*Figure 2.1: Exact 2D finite-volume modal electrostatic solutions (`Standard` mesh, $1\text{ GHz}$) for an edge-coupled microstrip pair ($w = 200\,\mu\text{m}$, $g = 100\,\mu\text{m}$, $t = 35\,\mu\text{m}$, $H = 200\,\mu\text{m}$, $\varepsilon_r = 4.2$). Left: odd mode ($\pm 1\text{ V}$) enforces an electric wall ($\phi = 0$) along $x = 0$, concentrating intense horizontal field inside the air gap ($Z_{\text{odd}} = 47.30\,\Omega$, $Z_{\text{diff}} = 94.61\,\Omega$, $\varepsilon_{\text{eff,odd}} = 2.458$). Right: even mode ($+1\text{ V}/+1\text{ V}$) enforces a magnetic wall ($\partial\phi/\partial x = 0$), pushing flux down through the FR-4 core ($Z_{\text{even}} = 84.96\,\Omega$, $Z_{\text{cm}} = 42.48\,\Omega$, $\varepsilon_{\text{eff,even}} = 3.180$) [[2](#ref-2), [3](#ref-3), [15](#ref-15)].*

### Coplanar Ground, Slotted Reference Planes & Conformal Solder Mask

- **Coplanar ground pours:** Grounded copper on the signal ply can be placed on both sides (symmetric or asymmetric clearances) or on **one side only** (representing a trace routed next to a single ground pour, with an infinite clearance on the open side).
- **Slotted reference planes:** A slot $[x_{\text{left}}, x_{\text{right}}]$ in the upper or lower reference plane splits that plane into two grounded conductor slabs inside the mesh. Fields penetrate through the slot to the next backing plane ply beyond it (passing through any non-reference copper plies as dielectric) or into open air if no backing plane exists.
- **Piecewise conformal solder mask:** Outer signal layers exposed to air may carry a solder-mask coating defined by its material $(\varepsilon_r, \tan\delta, f_{\text{ref}})$, thickness over the bare laminate $t_{\text{between}}$, and thickness over the copper top $t_{\text{over}}$. Let $z_{\text{surface}}$ be the laminate surface ($z_{\text{bottom}}$ for proud copper in air, or $z_{\text{top}}$ for copper pressed flush into the laminate). The solver models the conformal coating over all signal traces and coplanar pours with three piecewise regions based on horizontal distance $d_{\text{wall}}(x, z)$ outside the nearest conductor wall:

| Conformal Mask Region | Horizontal Extent | Mask Top Elevation |
| --- | --- | --- |
| **Over copper** | $d_{\text{wall}} < 0$ | $z_{\text{top}} + t_{\text{over}}$ (fills from $z_{\text{surface}}$) |
| **Sidewall shoulder** | $0 \le d_{\text{wall}} < w_{\text{side}}$, $w_{\text{side}} = 0.75\,t_{\text{between}}$ | $\max(z_{\text{shoulder}},\, z_{\text{surface}} + t_{\text{between}})$ where $z_{\text{shoulder}} = z_{\text{top}} + \min(0.75\,t_{\text{between}},\, t_{\text{over}})$ |
| **Open laminate** | $d_{\text{wall}} \ge w_{\text{side}}$ | $z_{\text{surface}} + t_{\text{between}}$ (fills from $z_{\text{surface}}$) |

The $0.75$ sidewall share keeps the wall coat from rising above the copper-top coat while letting thick laminate mask govern the outer level; [Section 10](#10-validation-uncertainty-budgets-limitations) quantifies the resulting ~2% uncertainty budget on masked surface lines.

---

## 3. Graded Non-Uniform Mesh Generation

Once the normalized cross-section, domain extents, and conformal mask boundaries are fixed, the computational box is discretized. Uniform Cartesian grids waste the vast majority of cells in the far air region while under-resolving micron-scale trace corners. Instead, the solver builds a **tensor-product graded mesh** $(x_0, \dots, x_{n_x}) \times (z_0, \dots, z_{n_z})$ anchored exactly on every geometric interface:

- **$x$-anchors:** Domain limits, every conductor's lower and upper left/right wall coordinates (at finest cell size $h_{\text{finest}} = f_{\text{preset}} \cdot L_{\text{feature}}$), and solder-mask sidewall edges $x_{\text{wall}} \pm w_{\text{side}}$.
- **$z$-anchors:** $z = 0$, every dielectric band top, every conductor bottom and top face (at $h_{\text{finest}}$), and solder-mask elevations ($z_{\text{between}}, z_{\text{over}}, z_{\text{shoulder}}$).

The smallest characteristic feature size is:

$$L_{\text{feature}} = \min\!\left(t,\; w - 2 u_{\text{etch}},\; g,\; c_{\min},\; H_{\text{below}},\; H_{\text{above}}\right)$$

where absent features (such as $g$ on a single-ended trace or an infinite clearance) are omitted. Near-coincident anchors within $\max(10^{-9} h_{\min}, 8 \epsilon_{\text{mach}} x_{\max})$ are merged, keeping the tighter target size. Forward and backward sweeps then enforce the linear growth bound $h_k \le h_{k \pm 1} + \gamma_m \lvert a_k - a_{k \pm 1}\rvert$ so no adjacent anchor requests a jump steeper than the preset growth rate $\gamma_m$.

### Smooth Integral-Space Placement & Count Locking

Within each interval $[a_0, a_1]$ of length $L = a_1 - a_0$ between adjacent anchors with target sizes $h_0$ and $h_1$, the desired cell width grows linearly at slope $\gamma_m$ from both ends until meeting at the peak width:

$$h_{\text{peak}} = \frac{h_0 + h_1 + \gamma_m L}{2}$$

The inverse cell-width integral over the rising and falling halves is:

$$I_{\text{rise}} = \frac{1}{\gamma_m} \ln\!\left(\frac{h_{\text{peak}}}{h_0}\right), \qquad I_{\text{fall}} = \frac{1}{\gamma_m} \ln\!\left(\frac{h_{\text{peak}}}{h_1}\right), \qquad I = I_{\text{rise}} + I_{\text{fall}}$$

The interval receives $N = \max(1, \lceil I \rceil)$ cells. Interior cell boundaries $k = 1, \dots, N-1$ are placed at equal steps $s_k = (k / N) I$ of the integral:

$$x(s_k) = \begin{cases} a_0 + \dfrac{h_0}{\gamma_m}\bigl(e^{\gamma_m s_k} - 1\bigr), & s_k \le I_{\text{rise}}, \\[8pt] a_1 - \dfrac{h_1}{\gamma_m}\bigl(e^{\gamma_m (I - s_k)} - 1\bigr), & s_k > I_{\text{rise}}. \end{cases}$$

This formulation provides a direct numerical benefit for inverse synthesis ([Section 9](#9-inverse-synthesis-along-trace-board-slicing)): when per-interval cell counts $\{N_m\}$ are **locked**, moving a trace width or gap smoothly deforms every cell boundary without discrete cell-count jumps, making $Z(w)$ and $Z(g)$ smooth, differentiable functions for root finding.

![Graded non-uniform mesh and Shortley-Weller cut-cell discretization of an etched microstrip with conformal solder mask](../assets/images/impedance_solver/graded_mesh.svg)

*Figure 3.1: Symmetric half-model ($x \ge 0$) graded tensor-product mesh generated with the `Standard` preset ($f = 1/16$, $\gamma_m = 0.30$) for an etched $1\text{ oz}$ microstrip with conformal solder mask. Left: exact settled anchor lines $a_k$ and graded cell expansion toward the open-air boundary ($120\,H$). Top right: magnified Shortley-Weller cut-cell distances $d_x, d_z$ from an adjacent dielectric cell center to the slanted copper wall. Bottom right: settled piecewise-linear target cell-width profile $h(x)$ governing integral-space placement.*

---

## 4. Finite-Volume Discretization & Shortley-Weller Cut-Cell Walls

In the quasi-TEM limit [[2](#ref-2), [3](#ref-3)], the transverse electric field derives from a scalar potential $\mathbf{E} = -\nabla\phi$ satisfying the inhomogeneous 2D Laplace equation in all dielectric regions:

$$\nabla \cdot \bigl(\varepsilon(x, z)\,\nabla \phi(x, z)\bigr) = 0$$

### Conservative 5-Point Stencil with Patankar Harmonic-Mean Interface Coupling

Potentials $\phi_{i,j}$ live at cell centers $(x_i, z_j)$ of rectangular control volumes $\Delta x_i \times \Delta z_j$. Integrating Gauss's law over each dielectric cell enforces exact discrete flux conservation across all four faces [[1](#ref-1)]:

$$\sum_{f \in \{E, W, N, S\}} G_f \bigl(\phi_{i,j} - \phi_f\bigr) = 0$$

Between two adjacent dielectric cells $(i, j)$ and $(i+1, j)$ with relative permittivities $\varepsilon_{i,j}$ and $\varepsilon_{i+1,j}$, continuity of normal electric displacement $D_n = -\varepsilon_0 \varepsilon \partial\phi/\partial n$ places the two half-cells in series, giving Patankar's harmonic-mean transmissibility [[1](#ref-1)]:

$$G_{i+1/2, j} = \frac{2\,\Delta z_j}{\dfrac{\Delta x_i}{\varepsilon_{i,j}} + \dfrac{\Delta x_{i+1}}{\varepsilon_{i+1,j}}}$$

and analogously in $z$ with face width $\Delta x_i$ and thicknesses $\Delta z_j, \Delta z_{j+1}$. Notice that even across sharp dielectric jumps (air $\varepsilon_r = 1$ to ceramic $\varepsilon_r = 10$), normal flux is conserved exactly to machine precision and the assembled linear system $A\boldsymbol{\phi} = \mathbf{b}$ is strictly symmetric positive definite (SPD).

### Shortley-Weller Axis-Aligned Cut-Cell Coupling for Slanted Walls

Any cell whose center $(x_i, z_j)$ lies inside a conductor polygon is eliminated as a Dirichlet node held at the conductor's potential. For a rectangular trace, the conductor edge coincides with the cell face, so the distance from a neighboring dielectric cell center to the copper is simply $\Delta x_i / 2$ or $\Delta z_j / 2$.

For **etched trapezoidal traces**, however, the slanted side wall cuts obliquely through columns of cells. Rather than smearing copper and dielectric via staircase material blending (which introduces severe staircasing bias in capacitance), the solver uses **Shortley-Weller axis-aligned cut-cell coupling** [[17](#ref-17)]: for each dielectric cell $(i, j)$ adjacent to a copper cell, the solver computes the exact horizontal distance $d_x = x_{\text{wall}}(z_j) - x_i$ (east) or $x_i - x_{\text{wall}}(z_j)$ (west) to the slanted copper wall at elevation $z_j$, and the exact vertical distance $d_z = z_{\text{face}}(x_i) - z_j$ (north) or $z_j - z_{\text{face}}(x_i)$ (south) to the conductor boundary at abscissa $x_i$:

$$G_{\text{wall}} = \frac{\varepsilon_{i,j}\,\Delta s_{\text{face}}}{\max\!\left(d_{\text{wall}},\; 0.05\,\Delta_{\text{cell}}\right)}$$

The $0.05$ cell-fraction floor prevents ill-conditioned spikes when a slanted wall grazes a cell center, while keeping the matrix a compact, SPD 5-point stencil. When integrating surface-current conductor loss along slanted side walls ([Section 7](#7-conductor-loss-skin-effect-surface-roughness)), fluxes entering any vertical staircase step of a slanted wall are summed into that row's side wall and assigned the true slanted arc length:

$$\Delta \ell_{\text{wall}} = \Delta z_j \sqrt{1 + \left(\frac{u_{\text{etch}}}{t}\right)^2}$$

### Modal Excitations

Each cross-section is driven at unit potential on its signal trace(s) and $0\text{ V}$ on all ground conductors (reference planes, slotted planes, coplanar pours, and top/bottom Dirichlet lids):

- **Single-ended trace:** trace at $+1\text{ V}$ (common drive).
- **Differential pair — odd mode:** right trace at $+1\text{ V}$, left trace at $-1\text{ V}$ (or $+1\text{ V}$ with Dirichlet $\phi = 0$ at $x = 0$ on a symmetric half-model).
- **Differential pair — even mode:** both traces at $+1\text{ V}$ (or $+1\text{ V}$ with Neumann $\partial\phi/\partial x = 0$ at $x = 0$ on a symmetric half-model).

---

## 5. Linear System Solver: MIC(0)-Preconditioned Conjugate Gradient

Because the 5-point finite-volume stencil $A$ is sparse, symmetric, and positive definite, the solver uses **Preconditioned Conjugate Gradient (PCG)** [[4](#ref-4)] directly on the structured 5-point storage (`diagonal`, `east`, `north`) without generic sparse-matrix index overhead.

### Modified Incomplete Cholesky MIC(0) Preconditioner

Standard Jacobi or uncompensated IC(0) preconditioning slows down quadratically as mesh aspect ratios grow in graded grids. The solver therefore builds a zero-fill **Modified Incomplete Cholesky (MIC(0))** factorization [[4](#ref-4)] with Gustafsson row-sum compensation $\omega = 0.97$ (where $e_k, n_k$ are the east and north off-diagonal couplings and $n_x$ is the grid row width):

$$d_k = a_{k,k} - e_{k-1}\bigl(e_{k-1} + \omega\, n_{k-1}\bigr)\,d_{k-1}^{-1} - n_{k - n_x}\bigl(n_{k - n_x} + \omega\, e_{k - n_x}\bigr)\,d_{k - n_x}^{-1}$$

Moving 97% of the dropped fill-in terms back onto the diagonal preserves low-frequency energy across long graded intervals, cutting iteration counts dramatically compared to uncompensated IC(0). If high contrast or extreme aspect ratio ever yields a non-positive pivot $d_k \le 0$, the safeguard substitutes the original diagonal entry $a_{k,k}$—trading a few iterations for guaranteed positive-definiteness of the preconditioner $M$.

### Convergence Criteria & Warm-Start Reuse

PCG iterates until the recursive residual satisfies:

$$\frac{\lVert \mathbf{r}_k \rVert_2}{\lVert \mathbf{b} \rVert_2} \le 10^{-9}$$

Because recursive residual updates can drift on high-contrast grids, convergence is only accepted after recomputing the true residual $\mathbf{b} - A\boldsymbol{\phi}$ and verifying that it remains within $10\times$ of the target ($\le 10^{-8}\lVert \mathbf{b}\rVert_2$). A hard cap of 2,000 iterations prevents runaway loops and returns a structured non-convergence error if tripped.

Two warm-start paths eliminate redundant linear-solver work:

1. **Filled-to-vacuum warm start:** For a heterogeneous stackup (such as a microstrip or masked line), the filled-dielectric solve runs first and its converged potential $\boldsymbol{\phi}_{\text{filled}}$ serves as the initial guess for the vacuum ($\varepsilon_r \equiv 1$) solve. When every dielectric cell shares the same permittivity (for example, a homogeneous stripline), the vacuum potential is identical up to a constant scaling and the vacuum solve is **skipped completely**.
2. **Frequency-sweep reuse:** Across a multi-frequency sweep on a fixed cross-section, the vacuum solve (which determines external inductance $L_{\text{ext}}$ and wall current distribution) is independent of frequency and runs **once per mode**. For lossless stacks, the filled solve also runs once; for dispersive lossy stacks, each frequency's filled solve warm-starts from the previous frequency's potential, reducing dispersive sweep iterations by $3\text{--}5\times$.

---

## 6. Charge Extraction & Complementary-Energy Bounds

### Gauss's Law Extraction & Line Parameters

From the converged potential at unit trace voltage ($\Delta V = 1\text{ V}$) in the filled dielectric and in vacuum, the solver sums the outward normal electric flux over every face of the driven trace(s) to obtain the normalized trace charge $Q_{\text{norm}} = Q / \varepsilon_0$ (per trace, doubled when a symmetric single-ended trace is solved on a half-model). Including the cell-size correction described below yields the per-unit-length capacitance $C$ and vacuum capacitance $C_0$, and hence the external inductance [[2](#ref-2)]:

$$C = \varepsilon_0 Q_{\text{filled}}, \qquad C_0 = \varepsilon_0 Q_{\text{vac}}, \qquad L_{\text{ext}} = \frac{\mu_0}{Q_{\text{vac}}} = \frac{1}{c_0^2 C_0}$$

In a lossless homogeneous line, $\varepsilon_{\text{eff},0} = C / C_0$ directly. In the full lossy dispersive solver, total series inductance adds the copper internal inductance $L = L_{\text{ext}} + X_{\text{int}} / \omega$ ([Section 7](#7-conductor-loss-skin-effect-surface-roughness)), and the complex propagation constant $\gamma = \alpha + j\beta = \sqrt{(R + j\omega L)(G + j\omega C)}$ yields the propagation-based parameters reported by the solver:

$$\lvert Z_c \rvert = \sqrt{\frac{\lvert R + j\omega L \rvert}{\lvert G + j\omega C \rvert}}, \qquad t_{\text{pd}} = \frac{\beta}{\omega}, \qquad v_p = \frac{1}{t_{\text{pd}}}, \qquad \varepsilon_{\text{eff}} = (t_{\text{pd}}\, c_0)^2 = \left(\frac{\beta c_0}{\omega}\right)^2$$

Note the distinction between the electrostatic ratio $C / C_0$ and the reported $\varepsilon_{\text{eff}} = (t_{\text{pd}} c_0)^2$: the latter includes slow-wave slowing from copper internal inductance and conductor/dielectric loss, matching high-speed CAD field-solver conventions. For differential pairs, two odd-mode lines act in series [[2](#ref-2)]:

$$Z_{\text{diff}} = 2 Z_{\text{odd}}, \qquad Z_{\text{cm}} = \frac{Z_{\text{even}}}{2}, \qquad L_{\text{diff}} = 2 L_{\text{odd}}, \qquad C_{\text{diff}} = \frac{C_{\text{odd}}}{2}, \qquad R_{\text{diff}} = 2 R_{\text{odd}}, \qquad G_{\text{diff}} = \frac{G_{\text{odd}}}{2}$$

### Complementary-Energy (Thomson-Prager-Synge) Capacitance Lower Bound

A classic theorem of electrostatics—Thomson's (Kelvin's) minimum-energy principle, generalized in finite-element analysis as the Prager-Synge hypercircle and complementary variational principle [[5](#ref-5)]—states that **any** divergence-free electric displacement field $\mathbf{D}$ carrying total charge $Q$ on the driven conductor has field energy greater than or equal to the exact electrostatic energy:

$$\frac{1}{2} \int_{\Omega} \frac{\lVert \mathbf{D} \rVert^2}{\varepsilon_0 \varepsilon}\, dA \ge \frac{Q^2}{2 C_{\text{exact}}} \implies C_{\text{exact}} \ge \frac{Q^2}{\int_{\Omega} \frac{\lVert \mathbf{D} \rVert^2}{\varepsilon_0 \varepsilon}\, dA}$$

Equivalently, for unit trace voltage ($\Delta V = 1\text{ V}$) with normalized charge $Q_{\text{norm}} = Q/\varepsilon_0$ and normalized flux energy $\mathcal{E}_{\text{RT}_0} = \int_{\Omega} \varepsilon \lVert \mathbf{E}_{\text{RT}_0}\rVert^2 dA$, minimizing over the scale factor gives the strict lower bound:

$$C_{\text{exact}} \ge \frac{\varepsilon_0 Q_{\text{norm}}^2}{\mathcal{E}_{\text{RT}_0}} \ge \varepsilon_0 \bigl(2 Q_{\text{norm}} - \mathcal{E}_{\text{RT}_0}\bigr)$$

Because the conservative finite-volume scheme enforces exact discrete flux balance on every dielectric cell, the four outward-normal face fields $[E_E, E_W, E_N, E_S]$ satisfy $(E_E + E_W)\Delta z_j + (E_N + E_S)\Delta x_i = 0$. Linearly interpolating $E_x$ from $-E_W$ on the west face to $+E_E$ on the east face—and $E_z$ from $-E_S$ on the south face to $+E_N$ on the north face—constructs the lowest-order **Raviart-Thomas ($\text{RT}_0$) $H(\text{div})$-conforming flux field** [[5](#ref-5)], whose divergence vanishes identically everywhere inside every dielectric cell.

Integrating the square of a linear function running from $-b$ to $+a$ gives $\frac{1}{3}(a^2 - ab + b^2)$, so the $\text{RT}_0$ energy over all dielectric cells is:

$$\mathcal{E}_{\text{RT}_0} = \sum_{\text{dielectric cells}} \varepsilon_{i,j}\,\Delta x_i\,\Delta z_j \left(\frac{E_E^2 - E_E E_W + E_W^2}{3} + \frac{E_N^2 - E_N E_S + E_S^2}{3}\right)$$

Comparing the cellwise face-endpoint mean square $\frac{1}{2}(E_E^2 + E_W^2)$ against the $\text{RT}_0$ mean square $\frac{1}{3}(E_E^2 - E_E E_W + E_W^2)$ isolates the positive-definite per-trace **energy defect**:

$$\Delta\mathcal{E} = \frac{1}{N_{\text{traces}}} \sum_{\text{dielectric cells}} \varepsilon_{i,j}\,\Delta x_i\,\Delta z_j\,\frac{(E_E + E_W)^2 + (E_N + E_S)^2}{6}$$

where $N_{\text{traces}} = 2$ for a full-model differential pair and $1$ otherwise. On grid-aligned rectangular walls ($d_{\text{wall}} = \Delta/2$), adding $1.0\,\Delta\mathcal{E}$ to $Q_{\text{norm}}$ lifts the finite-volume charge directly onto the complementary-energy lower bound $2 Q_{\text{norm}} - \mathcal{E}_{\text{RT}_0} = Q_{\text{norm}} + \Delta\mathcal{E}$ (Shortley-Weller cut-cell walls slightly perturb that cellwise identity at slanted faces).

### Why the 1.85 Cell-Size Extrapolation Works

Both the remaining discretization error $Q_{\text{exact}} - Q_{\text{norm}}$ and the computable energy defect $\Delta\mathcal{E}$ scale as $O(h^2)$ with cell size $h$—and their ratio is nearly constant across transmission-line geometries. The solver therefore forms the corrected normalized charge:

$$Q_{\text{corr}} = Q_{\text{norm}} + 1.85\,\Delta\mathcal{E}$$

Here $1.0\,\Delta\mathcal{E}$ reaches the strict complementary lower bound and the remaining $0.85\,\Delta\mathcal{E}$ extrapolates past it toward the continuum limit. Calibrated by comparing `Standard` meshes against far finer meshes across bare lines, the 1.85 multiplier reduces `Standard`-mesh discretization error by $5\text{--}10\times$ at negligible computational overhead.

> [!IMPORTANT]
> **Estimate vs. Bound:** While $\varepsilon_0(2 Q_{\text{norm}} - \mathcal{E}_{\text{RT}_0})$ is a mathematically proven lower bound for any converged mesh, the extrapolated value using $1.85\,\Delta\mathcal{E}$ is an **estimate**, not a strict bound. Furthermore, conductor loss integration ([Section 7](#7-conductor-loss-skin-effect-surface-roughness)) intentionally uses the **uncorrected** vacuum wall charge $Q_{\text{wall}}$ so the surface-current density stays internally consistent with the summed wall fluxes.

### Concrete Proof on Bare Surface Microstrip

Consider a standard $50\,\Omega$ bare microstrip: $380\,\mu\text{m}$ trace width, $35\,\mu\text{m}$ copper thickness, over $200\,\mu\text{m}$ of lossless $\varepsilon_r = 4.2$ dielectric:

- **Provable complementary-energy lower bound ($\text{RT}_0$):** $C_{\text{exact}} \ge 119.5\text{ pF/m}$ (proven strictly from a divergence-free flux field on `HighAccuracy`).
- **This solver (`Standard` mesh):** $C = 119.7\text{ pF/m}$ (within $0.2\%$ above the lower bound).
- **Commercial reference solver (Simbeor):** $C = 118.21\text{ pF/m}$, more than $1.2\text{ pF/m}$ below the provable lower bound.

In fact, across all 51 bare surface microstrip and coplanar benchmarks in the validation suite ([Section 10](#10-validation-uncertainty-budgets-limitations)), the commercial reference sits below the provable $\text{RT}_0$ lower bound on **48 of 51 lines**. The solver is intentionally *not* detuned to match that artifact.

![Complementary-energy capacitance lower bound convergence and RT0 cell flux stencil](../assets/images/impedance_solver/complementary_energy_bound.svg)

*Figure 6.1: Complementary-energy capacitance lower bound on bare $50\,\Omega$ microstrip `A-ms_h200-se-w380` ($w = 380\,\mu\text{m}$, $t = 35\,\mu\text{m}$, $H = 200\,\mu\text{m}$, $\varepsilon_r = 4.2$). Left: mesh convergence across `Fast` ($1/8$), `Standard` ($1/16$), `HighAccuracy` ($1/40$), and ultra-fine ($1/80$) grids showing raw finite-volume capacitance $C_{\text{raw}}$, the strict $\text{RT}_0$ lower bound $C_{\text{lower}} = \varepsilon_0(2 Q_{\text{norm}} - \mathcal{E}_{\text{RT}_0})$ shading the forbidden region below $119.61\text{ pF/m}$ (containing the commercial reference at $118.21\text{ pF/m}$), and the extrapolated solver output $C_{\text{corr}} = \varepsilon_0(Q_{\text{norm}} + 1.85\,\Delta\mathcal{E})$. Right: single $\text{RT}_0$ $H(\text{div})$-conforming flux cell $(i,j)$ and exact cellwise energy-defect identity [[1](#ref-1), [5](#ref-5)].*

---

## 7. Conductor Loss, Skin Effect & Surface Roughness

With $C$, $C_0$, and $L_{\text{ext}}$ established from the filled and vacuum electrostatic solves, series copper resistance $R$ and internal inductance $L_{\text{int}}$ are extracted directly from the converged vacuum field.

### Surface Current from Vacuum Field (Wheeler Principle)

In a quasi-TEM line at high frequency, the longitudinal surface current density $J_s$ on every conductor wall is strictly proportional to the outward normal electric displacement $D_{n,0} = \varepsilon_0 E_{n,0}$ of the **vacuum** electrostatic field (with total vacuum charge $Q_0 = \varepsilon_0 Q_{\text{vac}}$) [[6](#ref-6), [7](#ref-7)]:

$$\frac{J_s(s)}{I} = \frac{D_{n,0}(s)}{Q_0} = \frac{E_{n,0}(s)}{Q_{\text{vac}}}$$

Consequently, no separate magnetostatic solve is required. With skin depth:

$$\delta = \frac{1}{\sqrt{\pi f \mu_0 \sigma}}$$

(default annealed copper conductivity $\sigma_{\text{Cu}} = 5.8 \times 10^7\text{ S/m}$ at $20\,{}^\circ\text{C}$, giving $\delta \approx 2.09\,\mu\text{m}$ at $1\text{ GHz}$), the smooth-copper surface resistance is $R_s = 1 / (\sigma \delta)$. Summing over all discrete conductor wall segments $k$ with outward normalized vacuum flux $\psi_k$, segment length $\Delta \ell_k$, thin-slab factors $(R_{\text{slab},k}, X_{\text{slab},k})$, corner crowding factor $K_{\text{crowd},k}$, and roughness factors $(K_R, K_X)$ yields:

$$R = \frac{K_R}{\sigma \delta\, Q_{\text{wall}}^2\, N_{\text{lines}}} \sum_k R_{\text{slab},k}\, K_{\text{crowd},k}\, \frac{\psi_k^2}{\Delta \ell_k}, \qquad X_{\text{int}} = \frac{K_X}{\sigma \delta\, Q_{\text{wall}}^2\, N_{\text{lines}}} \sum_k X_{\text{slab},k}\, K_{\text{crowd},k}\, \frac{\psi_k^2}{\Delta \ell_k}$$

where $N_{\text{lines}}$ accounts for full-model pairs or half-model single lines. The internal inductance contribution is $L_{\text{int}} = X_{\text{int}} / \omega$. This integral matches Wheeler's incremental inductance rule [[6](#ref-6)] ($L_{\text{int}} = \frac{\delta}{2}\frac{\partial L_{\text{ext}}}{\partial n}$ and $R = \frac{R_s}{\mu_0}\frac{\partial L_{\text{ext}}}{\partial n}$) within $4\%$ on rectangular microstrips.

### Finite-Thickness Thin-Copper Slab Factor

When copper thickness $t$ is no longer large compared to skin depth $\delta$ (e.g., thin foil or low frequencies in the kHz–MHz range), fields penetrating from opposite faces interact. Modeling a conductor slab of thickness $t$ yields the exact surface impedance ratio relative to a semi-infinite half-space [[7](#ref-7)]:

$$R_{\text{slab}}(u) = \frac{\sinh u + \sin u}{\cosh u - \cos u}, \qquad X_{\text{slab}}(u) = \frac{\sinh u - \sin u}{\cosh u - \cos u}$$

where $u = t / \delta$ for two-sided conductors (signal traces and coplanar pours) and $u = 2t / \delta$ for single-sided reference planes (whose return current resides on the face viewing the trace). To guarantee numerical stability across all frequencies:

- **Thick-copper limit ($u > 40$):** $(R_{\text{slab}}, X_{\text{slab}}) = (1, 1)$ directly, preventing $\sinh(u)$ overflow.
- **Thin-copper / DC limit ($u < 10^{-2}$):** Exact closed-form evaluation suffers catastrophic cancellation in $\cosh u - \cos u$, so the solver switches smoothly to the Laurent/Maclaurin series:
  $$R_{\text{slab}}(u) = \frac{2}{u} + \frac{u^3}{90}, \qquad X_{\text{slab}}(u) = \frac{u}{3} - \frac{u^5}{1890}$$
  which keeps $R$ approaching the finite DC sheet resistance and $L_{\text{int}} = X_{\text{int}}/\omega$ finite and smooth all the way down to sub-hertz frequencies.

### Meixner Edge & Corner Current Crowding

Near a sharp conducting wedge of interior copper angle $\alpha$, electrostatic charge and high-frequency surface current diverge as a power law $J_s(r) \propto r^{\nu}$ with **Meixner's singularity exponent** [[8](#ref-8)]:

$$\nu = \frac{\pi}{2\pi - \alpha} - 1$$

Because conductor loss integrates $J_s^2$, the mean square of $r^\nu$ over a corner cell exceeds the square of the cell-averaged density by the exact analytical crowding factor:

$$K_{\text{crowd}}(\alpha) = \frac{\frac{1}{h}\int_0^h r^{2\nu}\,dr}{\left(\frac{1}{h}\int_0^h r^{\nu}\,dr\right)^2} = \frac{(1 + \nu)^2}{1 + 2\nu}$$

For a $90^\circ$ rectangular copper corner ($\alpha = \pi/2$), $\nu = -1/3$, yielding $K_{\text{crowd}} = (2/3)^2 / (1/3) = 4/3$, independent of cell size $h$. The solver applies $K_{\text{crowd}}$ to both $R$ and $X_{\text{int}}$ on every corner cell of horizontal faces and side walls.

For etched trapezoidal walls with positive undercut $u_{\text{etch}} = t / E_f$, the wide-face interior copper angle is $\alpha_{\text{wide}} = \arctan(t / u_{\text{etch}}) = \arctan(E_f)$ and the narrow-face angle is $\alpha_{\text{narrow}} = \pi - \alpha_{\text{wide}}$ (so $\alpha_{\text{wide}}$ sits at the lower face when the wide face is lower, and at the upper face when the wide face is upper). Because $\alpha_{\text{wide}} < \pi/2$ is acute, an idealized mathematical knife-edge would push $\nu \to -1/2$ and cause $1 + 2\nu \to 0$ (unbounded loss). Real etched foil edges are microscopically rounded, so the solver clamps $\alpha_{\text{eff}} = \max(\alpha, \pi/2)$. This prevents divergence, but makes etched-trace resistance an estimate: at $E_f = 2.5$ it reads $5\text{--}9\%$ below Wheeler's rule, steps by ~4% between $E_f = 3$ and $3.5$ where slanted walls cross cell corners, and can jump up to $20\%$ at $E_f = 1$ ($45^\circ$ wall, where `Standard` and `HighAccuracy` spread up to $16\%$ in resistance). Impedance and delay show no such steps.

### Surface Roughness Models

Copper foil teeth increase both conductor resistance and internal inductance once skin depth $\delta$ shrinks to the scale of the surface roughness parameter $S_R$ (`surface_m`). All five models share two parameters: $S_R \ge 0$ (m) and the high-frequency saturation ratio $\text{RF} \ge 1$ (`factor`; note that some CAD stackup files label this field as a percentage while still storing the dimensionless ratio $\ge 1$). Defining $s = \delta / S_R$, $\Delta_{\text{RF}} = \text{RF} - 1$, and the snowball absorption kernel $S(s) = \left(1 + s + \tfrac{1}{2} s^2\right)^{-1}$:

| Model Key | Resistance Factor $K_R(s)$ | Internal Reactance Factor $K_X(s)$ | Engineering Tradeoffs & Reference |
| --- | --- | --- | --- |
| `modified_hammerstad` | $1 + \Delta_{\text{RF}}\,\dfrac{2}{\pi}\arctan\!\left(\dfrac{1.4}{s^2}\right)$ | $K_X = K_R$ | Widely adopted empirical model; generalizes classic Hammerstad-Bekkadal ($\text{RF} = 2$) to arbitrary saturation ratios; easy to fit from RMS roughness $R_q$ [[10](#ref-10)]. |
| `modified_groiss` | $1 + \Delta_{\text{RF}}\,\exp\!\left(-(0.5\,s)^{1.6}\right)$ | $K_X = K_R$ | Smooth exponential transition; widely used in PCB stackup editors alongside Hammerstad [[11](#ref-11)]. |
| `huray_snowball` | $1 + \Delta_{\text{RF}}\,S(s)$ | $K_X = K_R$ | Physics-based matte-foil model treating copper nodules as stacked spheres; accurate at mmWave when fit to SEM nodule radius and Hall-Huray ratio [[12](#ref-12)]. |
| `hemispherical` | $1 + \Delta_{\text{RF}}\,\max\!\left(0,\; 1.5\,S(s) - 0.5\right)$ | $K_X = K_R$ | Hall's hemispherical boss model; for $s > \sqrt{5} - 1 \approx 1.236$ (below the roughness onset frequency) the raw formula dips below unity, so it is clamped to smooth copper ($1.0$) [[13](#ref-13)]. |
| `huray_bracken` | $1 + \Delta_{\text{RF}}\,S(s)$ | $1 + \Delta_{\text{RF}}\,(1 + s)\,S(s)$ | **Causal complex** extension of Huray; $K_X > K_R$ across the transition band preserves Kramers-Kronig causality of rough-surface impedance [[14](#ref-14)]. |

When $S_R = 0$, all five models return $(1, 1)$.

![Conductor surface roughness models and finite-thickness thin-copper slab factors](../assets/images/impedance_solver/conductor_loss_physics.svg)

*Figure 7.1: Conductor loss physics computed directly from the solver's conductor routines ($\sigma = 5.8 \times 10^7\text{ S/m}$, $1\text{ oz}$ copper $t = 35\,\mu\text{m}$). Left: all five surface roughness resistance factors $K_R(f)$ plus the causal Huray-Bracken internal reactance factor $K_X(f)$ over $10\text{ MHz}$–$50\text{ GHz}$ at $S_R = 1.0\,\mu\text{m}, \text{RF} = 2.0$, highlighting Hall's smooth-copper clamp below $s = \sqrt{5}-1$ ($f < 2.86\text{ GHz}$) and Bracken's Kramers-Kronig reactive lead. Right: finite-thickness slab factors $R_{\text{slab}}(u)$ and $X_{\text{slab}}(u)$ vs. $u = t/\delta$ on log–log axes (top axis: equivalent frequency for $1\text{ oz}$ copper), showing the continuous Taylor-series seam at $\text{THIN} = 10^{-2}$ and the thick-copper skin-effect regime $u \ge 2$ [[6](#ref-6), [7](#ref-7), [10](#ref-10), [11](#ref-11), [12](#ref-12), [13](#ref-13), [14](#ref-14)].*

---

## 8. Dielectric Dispersion & Attenuation

Alongside conductor skin and roughness losses, non-ideal laminates introduce shunt dielectric conductance $G$ and causal permittivity dispersion $\varepsilon_r(f)$, completing the $R, L, G, C$ parameters needed for complex propagation.

### Energy-Weighted Effective Loss Tangent

In a multi-dielectric section (laminate, solder mask, air), each material dissipates power in proportion to its local stored electric energy. By first-order perturbation theory [[7](#ref-7)], the effective loss tangent of the mode is the energy-weighted average over all dielectric cells:

$$\tan\delta_{\text{eff}} = \frac{\sum_{i,j \notin \text{Cu}} \varepsilon_{i,j}\,\tan\delta_{i,j}\,\lVert \mathbf{E}_{i,j} \rVert^2\,\Delta x_i\,\Delta z_j}{\sum_{i,j \notin \text{Cu}} \varepsilon_{i,j}\,\lVert \mathbf{E}_{i,j} \rVert^2\,\Delta x_i\,\Delta z_j}$$

giving the shunt dielectric conductance $G = \omega C \tan\delta_{\text{eff}}$.

### Djordjevic-Sarkar Wideband Causal Dielectric Dispersion

Real FR-4 and low-loss laminates exhibit nearly constant $\tan\delta$ across decades of frequency, which by the **Kramers-Kronig causality relations** requires relative permittivity $\varepsilon_r(f)$ to decrease logarithmically with frequency. The solver implements the **Djordjevic-Sarkar wideband Debye model** [[9](#ref-9)] with fixed relaxation corner frequencies:

$$f_{\text{low}} = 10^5\text{ Hz}, \qquad f_{\text{high}} = 10^{12}\text{ Hz}$$

Defining the real and negated-imaginary parts of $\ln\!\left(\frac{f_{\text{high}} + j f}{f_{\text{low}} + j f}\right)$:

$$L(f) = \frac{1}{2}\ln\!\left(\frac{f_{\text{high}}^2 + f^2}{f_{\text{low}}^2 + f^2}\right), \qquad \Phi(f) = \arctan\!\left(\frac{f}{f_{\text{low}}}\right) - \arctan\!\left(\frac{f}{f_{\text{high}}}\right)$$

one datasheet measurement $(\varepsilon_r(f_{\text{ref}}), \tan\delta(f_{\text{ref}}))$ uniquely determines the relaxation slope $m = \varepsilon_r(f_{\text{ref}})\tan\delta(f_{\text{ref}}) / \Phi(f_{\text{ref}})$, and hence the causal material properties at any solve frequency $f$:

$$\varepsilon_r(f) = \varepsilon_r(f_{\text{ref}}) + m\bigl(L(f) - L(f_{\text{ref}})\bigr), \qquad \tan\delta(f) = \frac{m\,\Phi(f)}{\varepsilon_r(f)}$$

Inside the mid-band ($f_{\text{low}} \ll f \ll f_{\text{high}}$), $\Phi(f) \approx \pi/2$ and $\varepsilon_r(f)$ drops by approximately $\frac{2}{\pi}\ln(10)\,\varepsilon_r \tan\delta \approx 1.466\,\varepsilon_r \tan\delta$ per frequency decade. Lossless materials ($\tan\delta = 0$) are non-dispersive. For lossy materials, the solver enforces $f_{\text{ref}} \in [10^5, 10^{12}]\text{ Hz}$ and rejects extreme combinations whose extrapolated permittivity would drop below $\varepsilon_r(f) = 1.0$.

### Two-Regime Cancellation-Free Attenuation Split

From the telegrapher's equations [[2](#ref-2)], the complex propagation constant is:

$$\gamma = \alpha + j\beta = \sqrt{(R + j\omega L)(G + j\omega C)} = \sqrt{a + j b}$$

where $a = R G - \omega^2 L C$, $b = \omega(R C + G L)$, and $M = \sqrt{a^2 + b^2}$. Evaluating $\alpha = \sqrt{(M + a)/2}$ directly in the standard PCB inductive regime ($a < 0$, $\omega L \gg R$, $\omega C \gg G$) suffers catastrophic floating-point cancellation because $M \approx -a$. The solver therefore uses a two-regime formulation:

- **Inductive regime ($a \le 0$, standard RF/high-speed PCB operation):** Compute the well-conditioned phase constant first, then obtain attenuation without cancellation:
  $$\beta = \sqrt{\frac{M - a}{2}}, \qquad \alpha = \frac{b}{2\beta}, \qquad \alpha_c = \frac{\omega R C}{2\beta}, \qquad \alpha_d = \frac{\omega G L}{2\beta}$$
  Notice that $\alpha_c + \alpha_d \equiv \alpha$ identically to machine precision, and in the low-loss limit ($\beta \approx \omega\sqrt{LC}$) this reduces smoothly to the classic textbook formulas $\alpha_c \approx \frac{R}{2 Z_0}$ and $\alpha_d \approx \frac{G Z_0}{2}$.
- **Low-frequency RC regime ($a > 0$, very low frequencies where $RG > \omega^2 LC$):** Compute $\alpha$ first and split proportionally:
  $$\alpha = \sqrt{\frac{M + a}{2}}, \qquad \beta = \frac{b}{2\alpha}, \qquad \alpha_c = \alpha\,\frac{R C}{R C + G L}, \qquad \alpha_d = \alpha\,\frac{G L}{R C + G L}$$

Attenuation in nepers per meter converts to field/voltage attenuation in decibels per meter via:

$$\alpha_{\text{dB/m}} = \frac{20}{\ln 10}\,\alpha_{\text{Np/m}} \approx 8.68589\,\alpha_{\text{Np/m}}$$

Because a differential pair's two odd-mode lines propagate at the same phase velocity and decay rate, $\gamma$, $\alpha$, $\alpha_c$, $\alpha_d$, and $t_{\text{pd}}$ are **not** scaled by $2$ in differential mode.

![Djordjevic-Sarkar causal dielectric dispersion and broadband microstrip attenuation split](../assets/images/impedance_solver/dispersion_and_attenuation.svg)

*Figure 8.1: Causal dielectric dispersion and broadband attenuation from `at_frequency` and `sweep_frequencies`. Left: Djordjevic-Sarkar wideband Debye dispersion $\varepsilon_r(f)$ (solid, left axis) and $\tan\delta(f)$ (dashed, right axis) from $1\text{ kHz}$ to $10\text{ THz}$ for FR-4 ($\varepsilon_r = 4.2, \tan\delta = 0.020$ at $1\text{ GHz}$) and a low-loss laminate ($\varepsilon_r = 3.5, \tan\delta = 0.004$ at $10\text{ GHz}$), marking the relaxation corners $f_{\text{low}} = 100\text{ kHz}$ and $f_{\text{high}} = 1\text{ THz}$. Right: exact cancellation-free attenuation split $\alpha_{\text{total}} \equiv \alpha_c + \alpha_d$ (dB/m) for a $50\,\Omega$ FR-4 microstrip ($w = 380\,\mu\text{m}, t = 35\,\mu\text{m}, H = 200\,\mu\text{m}$, Modified Hammerstad $S_R = 1\,\mu\text{m}, \text{RF} = 2$) vs. smooth copper, highlighting the $\alpha_c = \alpha_d$ crossover near $483\text{ MHz}$ [[2](#ref-2), [7](#ref-7), [9](#ref-9), [10](#ref-10)].*

---

## 9. Inverse Synthesis & Along-Trace Board Slicing

Chapters 2–8 define the forward 2D cross-section solve. Two higher-level workflows build directly on it: inverse geometry synthesis for stackup design and along-trace slicing for routed PCB nets.

### Inverse Dimension Synthesis (Brent's Method with Re-Locked Meshes)

To find the trace width $w$ or pair gap $g$ that achieves a target impedance $Z_{\text{target}}$ within user bounds $[d_{\min}, d_{\max}]$, the solver finds the root of the dimensionless log-error function:

$$f(\ln d) = \ln\!\left(\frac{Z(d)}{Z_{\text{target}}}\right) = 0$$

Working in logarithmic coordinates turns the near-power-law $Z(d)$ curve into a nearly linear function. For etched width synthesis, $d_{\min}$ is raised to at least $2t / E_f + 0.05\,t$ so the narrow face stays physically valid. The synthesis pipeline runs in three phases:

1. **Exponential bracketing ($1.6\times$ step):** Starting from the current dimension (clamped to bounds), the solver steps outward by factors of $1.6$ in the expected monotonic direction (wider lowers $Z$; wider gap raises $Z_{\text{diff}}$). Because gap-over-slot curves can be non-monotonic (rising then falling as the pair straddles a slot edge), if the primary direction fails to bracket a sign change, the solver automatically searches the opposite direction before reporting `TargetUnreachable` (along with the impedances at both bounds).
2. **Brent's method [[18](#ref-18)] on a locked mesh:** The solver locks the mesh cell counts $\{N_m\}$ at the geometric midpoint $\sqrt{d_{\text{low}} d_{\text{high}}}$ so $f(\ln d)$ is strictly smooth, then runs Brent's safeguarded inverse-quadratic / secant / bisection root finder to $\lvert \Delta \ln d \rvert \le 10^{-6}$ (capped at 60 steps).
3. **Fixed-point mesh refinement & final fresh solve:** Because the first bracket used cell counts from a nearby dimension, the solver re-locks the mesh at the candidate root $d^*$, re-solves on the narrow bracket $[d^*/1.03,\, 1.03\,d^*]$ (up to 4 refinement passes until $\lvert \ln(d_{\text{new}}/d_{\text{prev}})\rvert \le 2 \times 10^{-6}$), and executes one final fresh forward solve on the natural unlocked mesh. Right on a discrete cell-count boundary, the fresh solve can differ from the locked root by up to $0.1\%$.

### Along-Trace Board Cross-Section Slicing

Real PCB nets rarely keep one constant cross-section from driver to receiver: traces neck down through BGA pin fields, cross split-plane antipads and voids, enter and exit coplanar ground pours, transition between rigid and flex substacks, and fan out from uncoupled differential breakouts into tightly coupled pairs. Board-level trace slicing composes the 2D field solver along routed copper using the following pipeline:

1. **Route filtering & station sampling:** Routed tracks and arcs are filtered to exclude keepouts, teardrops, polygon hatch strokes, and non-copper objects. Each segment of length $L_{\text{seg}}$ receives $N = \max(1, \lceil L_{\text{seg}} / \Delta s_{\text{eff}} \rceil)$ samples, where $\Delta s_{\text{eff}}$ starts at `step_mm` (default `0.5 mm`) and coarsens automatically if needed to keep a net within `max_stations` (default `500`). For $N = 1$, the segment is sampled at its midpoint; for $N \ge 2$, $N$ uniform stations span between inset endpoints $\min(0.25 L_{\text{seg}},\, 0.5 w)$ from each end. Endpoint insets shift only the sample coordinate—integration weights $\Delta s_k$ always sum to the **exact full routed segment length** ($\sum_k \Delta s_k = L_{\text{routed}}$) so total delay and total trace capacitance are preserved.
2. **Differential-pair mate matching & midpoint ray centering:** For differential pairs, segments on the negative (`N`) net are projected onto perpendicular rays from each positive (`P`) station on the same layer (requiring the projection to fall within the `N` segment with perpendicularity tolerance $\le 0.26$, angle difference $\le 15^\circ$, positive edge-to-edge gap within $5 \max(w, H_{\text{est}})$, width ratio $\lvert w_P - w_N \rvert / w_{\text{avg}} \le 0.25$, and no third-net copper between `P` and `N`). When coupled, the slice ray is **re-centered at the pair midpoint** $\mathbf{p}_{\text{mid}} = \frac{1}{2}(\mathbf{p}_P + \mathbf{p}_N)$ so coplanar clearances and plane voids are measured symmetrically relative to the pair's true center, excluding both `P` and `N` copper from coplanar ground.
3. **Exact 1D internal-plane antipad & void extraction:** Rather than running expensive full-board 2D polygon booleans, each station casts a perpendicular 1D scan ray of half-width $R_{\text{scan}} = \max(5 H_{\text{est}},\, 3 W_{\text{total}} + 2 g,\, 1.5\text{ mm})$ (where $W_{\text{total}} = 2w + g$ when coupled and $w$ when single-ended), expanded per candidate reference layer to $\max(R_{\text{scan}},\, 4.5 H)$ using that layer's actual vertical spacing $H$. On internal split planes, positive plane regions and negative antipad/clearance regions are combined analytically in 1D ($\text{union}(\text{positive}) \setminus \text{union}(\text{negative})$) using even-odd ring parity—because the negative clearance items encode only the inter-spoke air gaps around thermal reliefs, relief spokes stay intact automatically. Numerical slivers below $10\,\mu\text{m}$ are filtered. Any gap overlapping the return-current window $W_{\text{ret}} = \max(4 H,\, 2 W_{\text{total}})$ becomes a `PlaneVoid` [[15](#ref-15)], and any backing copper layer strictly beyond the slotted plane is promoted to a reference plane so the solver captures the true return path (including multi-layer amplifier/TIA cutouts).
4. **Coplanar ground classification & missing-reference handling:** Foreign same-layer planes and polygon pours (unconditionally) plus fills and regions with span $\ge 2w$ are extracted as one-sided or two-sided coplanar ground without relying on net-name heuristics. Stations with zero reference planes on both sides are flagged as `NoReferencePlane` (excluding them from nominal impedance statistics rather than aborting the net).
5. **Station quantization cache & routed-trace parasitic capacitance:** Cross-section keys quantize widths, gaps, and tight coplanar clearances ($\le 2w$) to $1\,\mu\text{m}$ and void edges / far coplanar clearances ($> 2w$) to $5\,\mu\text{m}$, giving high cache hit rates across curves and circular antipads (typically under 150 ms per net). Cumulative parasitic capacitance integrates the local per-length capacitance along the route:
   $$C_{\text{total}} = \sum_k c_k\,\Delta s_k$$
   For differential pairs, $c_k$ is reported consistently as differential-mode capacitance $C_{\text{diff}}$ ($\frac{1}{2} C_{\text{odd}}$ when coupled, $\frac{1}{2} C_{\text{se}}$ on symmetric uncoupled breakouts) alongside single-trace totals so there is no unphysical $2\times$ jump at breakouts.

> [!IMPORTANT]
> **Parasitic Capacitance Scope:** Trace-slicer capacitance $C_{\text{total}}$ (reported under scope `routed_trace_copper_only`) integrates **routed trace copper only**. It explicitly excludes component pads, via barrels/antipads, teardrops, IC pin capacitance, and copper pours/fills. For full-net lumped capacitive budgets, add pad, via, and device-pin parasitics separately.

---

## 10. Validation, Uncertainty Budgets & Limitations

To establish practical engineering confidence bounds, the solver is evaluated against a controlled commercial field-solver fixture and saved production board stackups, followed by explicit numerical limitations.

### Reference Benchmark Suite

The solver is continuously verified against a **264-case reference benchmark fixture** captured from commercial Simbeor field-solver evaluations: **223 forward transmission-line cases (Tiers A–D)** and **41 inverse synthesis cases (Tier E: 40 solvable targets + 1 intentionally unreachable target)**.

Summary of `Standard`-mesh differences vs. the reference fixture (mean / worst percent):

| Benchmark Tier & Topology | Cases | $Z$ Mean / Worst (%) | Delay Mean / Worst (%) | $L$ Mean / Worst (%) | $C$ Mean / Worst (%) |
| --- | --- | --- | --- | --- | --- |
| Tier A — bare, buried | 37 | $-0.08$ / $-0.31$ | $-0.02$ / $-0.16$ | $-0.11$ / $-0.30$ | $+0.06$ / $+0.33$ |
| Tier A — bare, surface | 51 | $-0.80$ / $-1.33$ | $+0.24$ / $-0.87$ | $-0.56$ / $-1.70$ | $+1.04$ / $+1.86$ |
| Tier B — solder mask, surface | 33 | $+0.04$ / $+1.49$ | $-0.41$ / $-1.80$ | $-0.37$ / $-0.59$ | $-0.44$ / $-3.24$ |
| Tier C — etched & pressed, buried | 19 | $-0.07$ / $-0.21$ | $+0.00$ / $+0.26$ | $-0.06$ / $+0.39$ | $+0.07$ / $+0.22$ |
| Tier C — etched & pressed, surface | 17 | $-0.76$ / $-0.97$ | $+0.19$ / $+0.59$ | $-0.57$ / $-0.72$ | $+0.96$ / $+1.56$ |
| Tier D — lossy & rough, buried | 33 | $-0.06$ / $-0.09$ | $+0.02$ / $+0.05$ | $-0.04$ / $-0.04$ | $+0.07$ / $+0.14$ |
| Tier D — lossy & rough, surface | 33 | $-0.81$ / $-1.00$ | $+0.41$ / $+0.47$ | $-0.40$ / $-0.75$ | $+1.22$ / $+1.32$ |

**Key benchmark observations:**

- **Buried lines:** All 89 buried stripline and embedded lines across Tiers A, C, and D fall within the $0.5\%$ target in $Z$, delay, $L$, and $C$ (and $1.0\%$ in $\varepsilon_{\text{eff}}$), with no exceptions.
- **Tracked surface-line exceptions:** Goals are $1.0\%$ for Tier A and $1.5\%$ for Tiers B–D ($2\,\mu\text{m}$ or $0.5\%$ for Tier E synthesis). Exactly **45 of 223 forward lines** and **4 of 41 synthesis cases** carry named exception bounds (and the test suite fails if a named exception later passes its goal, preventing stale waivers):
  - *Bare surface lines:* 33 capacitance (worst $+1.86\%$), 8 $\varepsilon_{\text{eff}}$ (worst $-1.73\%$), 5 impedance (worst $-1.33\%$ at $\varepsilon_r = 10$), and 4 inductance (worst $-1.70\%$). As proved in [Section 6](#6-charge-extraction-complementary-energy-bounds), the reference sits below the mathematically proven $\text{RT}_0$ capacitance lower bound on 48 of 51 bare surface lines, and its inductance on one $100\,\mu\text{m}$ trace drifts with permittivity ($492.2$, $494.7$, and $499.0\text{ nH/m}$ for $\varepsilon_r = 2.2, 4.2, 10$) even though a non-magnetic dielectric cannot alter external inductance.
  - *Masked surface lines:* 2 delay (worst $-1.80\%$), 7 $\varepsilon_{\text{eff}}$ (worst $-3.57\%$), and 6 capacitance (worst $-3.24\%$), concentrated where laminate mask ($50\,\mu\text{m}$) is much thicker than over-copper mask ($20\,\mu\text{m}$) and the reference behaves as if mask between traces stands taller than the over-copper coat.
  - *Tier E synthesis:* 4 masked differential pairs on thin $76\,\mu\text{m}$ prepreg differ by $2.3\text{--}3.6\,\mu\text{m}$ (where $1\%$ impedance corresponds to more than $2\,\mu\text{m}$).
- **1 GHz fixture scope caveat:** The reference host always evaluates at **$1\text{ GHz}$**; the frequency field in a reference request specifies the dielectric measurement frequency $f_{\text{ref}}$. Thus the fixture directly validates wideband dispersion *from* arbitrary $f_{\text{ref}}$ *to* $1\text{ GHz}$, while accuracy at other solve frequencies rests on the physical telegrapher, skin-effect, and dispersion equations (verified by internal physics tests from $10^{-6}\text{ Hz}$ to $20\text{ GHz}$).
- **Surface-roughness internal inductance:** All five roughness models match the reference's shape vs. $S_R$ and $\text{RF}$, though on surface lines the roughness-induced $\Delta L_{\text{int}}$ is ~16% smaller (~0.2% of total $L$) because the reference assigns smooth surface copper that much more baseline internal inductance; Wheeler's incremental inductance rule [[6](#ref-6)] supports this solver's smooth-copper baseline.

### Independent Real-Board Saved-Profile Audit

As an independent check outside the synthetic fixture, the solver was audited against **135 distinct saved impedance profiles across 14 real production multi-layer boards** (plus 4 saved rows specifying no reference plane, which are reported as unsolved):

| Saved Board Profile Group | Mean Absolute $Z$ Diff | Worst $Z$ Diff | Mean Absolute Delay Diff | Worst Delay Diff |
| --- | --- | --- | --- | --- |
| Buried lines (stripline / dual-ref) | $0.10\%$ | $1.4\%$ | $0.09\%$ | $0.5\%$ |
| Masked surface lines | $0.72\%$ | $3.1\%$ | $0.79\%$ | $2.0\%$ |
| Bare surface lines (5 profiles) | — | $\le 1.2\%$ | — | — |

The worst masked-surface outliers occur on thin outer copper beneath thick solder mask—cases where the saved board profiles for mirrored top and bottom layers already differ from each other by $1.3\%$.

### Uncertainty Budgets & Explicit Numerical Limitations

Engineers relying on solver numbers for stackup sign-off should keep these explicit limits in mind:

1. **Solder-mask uncertainty (~2%):** Because the $0.75$ sidewall factor was calibrated against reference data that itself carries ~1% step artifacts and unknown residual bare-copper offset, plan for a **~2% uncertainty budget on masked outer-layer lines** (rather than the sub-percent mean differences in the table). In addition, real liquid photoimageable (LPI) solder-mask thickness varies significantly across fab houses and copper density.
2. **Etched-trace resistance & aggressive etch (`etch_factor < 1`):** Acute-corner clamping ($\alpha \ge \pi/2$) makes etched-trace resistance an estimate ($5\text{--}9\%$ below Wheeler's rule at $E_f = 2.5$; up to $20\%$ step jumps and $16\%$ `Standard`/`HighAccuracy` spread at $E_f = 1$). Etch factors below $1$ are solvable, but `Standard` mesh accuracy in impedance can degrade to $1\text{--}3\%$—switch to `HighAccuracy` for severe undercut.
3. **Thin copper below skin-effect limit ($t < 2\delta$):** Because surface current is distributed from the vacuum electrostatic field (skin-effect limit) and scaled by the 1D slab factor, resistance and internal inductance are estimates once copper thickness drops below roughly two skin depths (e.g., low-MHz or sub-MHz operation).
4. **Lossy dielectric reference band:** Lossy dielectrics ($\tan\delta > 0$) must specify $f_{\text{ref}} \in [100\text{ kHz}, 1\text{ THz}]$, and extreme $(\tan\delta, f_{\text{ref}}, f)$ combinations that would extrapolate $\varepsilon_r(f) < 1.0$ are refused.
5. **Single-ply topology limit:** The 2D solver models **at most two equal-width traces on one copper ply** (single-ended or edge-coupled pair). Multi-conductor buses (3+ coupled traces, crosstalk matrices) and broadside-coupled pairs on separate layers are outside scope.
6. **Asymmetric differential-pair modal caveat:** When a differential pair sits over an off-center slot or uneven/one-sided coplanar ground, the $+1\text{ V}/-1\text{ V}$ and $+1\text{ V}/+1\text{ V}$ excitations are approximations to the true eigenmodes, and mode conversion ($S_{cd21}$ / $S_{dc21}$) is not computed.
7. **Quasi-TEM ceiling (when to escalate to 3D EM):** This is a 2D quasi-TEM solver—it does not model higher-order waveguide/surface-wave modes, radiation loss, modal dispersion (beyond dielectric Djordjevic-Sarkar and copper internal inductance), glass-weave fiber skew, or 3D discontinuities (via transitions, backdrill stubs, connector launches, pad capacitance, or sharp mitered bends). Escalate to a 3D full-wave EM solver when analyzing >25 GHz launches, resonant via stubs, package breakouts, or radiated EMI.

---

## 11. References

<a id="ref-1"></a>
**[1] S. V. Patankar**, *Numerical Heat Transfer and Fluid Flow*, Hemisphere Publishing / McGraw-Hill, 1980. (Conservative finite-volume discretization and harmonic-mean interface diffusivity across piecewise-discontinuous media.)

<a id="ref-2"></a>
**[2] C. R. Paul**, *Analysis of Multiconductor Transmission Lines*, 2nd ed., Wiley-IEEE Press, 2008. (Quasi-TEM transmission-line theory, per-unit-length $R, L, G, C$ matrices, telegrapher's equations, and odd/even modal decomposition.)

<a id="ref-3"></a>
**[3] M. N. O. Sadiku**, *Numerical Techniques in Electromagnetics with MATLAB*, 3rd ed., CRC Press, 2009. (2D electrostatic boundary-value formulations for microstrip, stripline, and coplanar waveguide structures.)

<a id="ref-4"></a>
**[4] M. R. Hestenes & E. Stiefel**, "Methods of Conjugate Gradients for Solving Linear Systems," *Journal of Research of the National Bureau of Standards*, vol. 49, no. 6, pp. 409–436, 1952; **Y. Saad**, *Iterative Methods for Sparse Linear Systems*, 2nd ed., SIAM, 2003; **I. Gustafsson**, "A Class of First Order Factorization Methods," *BIT Numerical Mathematics*, vol. 18, pp. 142–156, 1978. (Preconditioned Conjugate Gradient and Gustafsson-compensated `MIC(0)` incomplete Cholesky factorization.)

<a id="ref-5"></a>
**[5] W. Thomson (Lord Kelvin)**, "Theorems with Reference to the Solution of Certain Partial Differential Equations," *Cambridge and Dublin Mathematical Journal*, vol. 3, pp. 84–87, 1848; **W. Prager & J. L. Synge**, "Approximations in Elasticity Based on the Concept of Function Space," *Quarterly of Applied Mathematics*, vol. 5, pp. 241–269, 1947; **J. L. Synge**, *The Hypercircle in Mathematical Physics*, Cambridge University Press, 1957; **P.-A. Raviart & J. M. Thomas**, "A Mixed Finite Element Method for 2nd Order Elliptic Problems," *Lecture Notes in Mathematics*, vol. 606, pp. 292–315, Springer, 1977; **M. Ainsworth & J. T. Oden**, *A Posteriori Error Estimation in Finite Element Analysis*, Wiley, 2000. (Complementary-energy capacitance lower bound, $\text{RT}_0$ $H(\text{div})$-conforming flux reconstruction, and energy-defect error estimation.)

<a id="ref-6"></a>
**[6] H. A. Wheeler**, "Formulas for the Skin Effect," *Proceedings of the IRE*, vol. 30, no. 9, pp. 412–424, Sept. 1942. (Incremental inductance rule linking surface-current conductor loss and internal inductance to external inductance sensitivity.)

<a id="ref-7"></a>
**[7] S. Ramo, J. R. Whinnery & T. Van Duzer**, *Fields and Waves in Communication Electronics*, 3rd ed., Wiley, 1994; **R. E. Collin**, *Foundations for Microwave Engineering*, 2nd ed., IEEE Press / Wiley, 2001. (Finite-thickness conductor slab surface impedance and energy-weighted dielectric loss perturbation.)

<a id="ref-8"></a>
**[8] J. Meixner**, "The Behavior of Electromagnetic Fields at Edges," *IEEE Transactions on Antennas and Propagation*, vol. 20, no. 4, pp. 442–446, July 1972. (Wedge/corner field singularity exponent $\nu = \pi/(2\pi - \alpha) - 1$ governing corner current crowding.)

<a id="ref-9"></a>
**[9] A. R. Djordjevic, R. M. Biljic, V. D. Likar-Smiljanic & T. K. Sarkar**, "Wideband Frequency-Domain Characterization of FR-4 and Time-Domain Causality," *IEEE Transactions on Electromagnetic Compatibility*, vol. 43, no. 4, pp. 662–667, Nov. 2001. (Wideband Debye causal dielectric dispersion model.)

<a id="ref-10"></a>
**[10] E. O. Hammerstad & F. Bekkadal**, *Microstrip Handbook*, ELAB Report STF44 A74169, Norwegian Institute of Technology, 1975; **E. Hammerstad & Ø. Jensen**, "Accurate Models for Microstrip Computer-Aided Design," *IEEE MTT-S International Microwave Symposium Digest*, pp. 407–409, May 1980; **Y. Shlepnev & C. Nwachukwu**, "Roughness Characterization for Interconnect Analysis," *IEEE International Symposium on Electromagnetic Compatibility*, pp. 518–523, Aug. 2011. (Closed-form microstrip cross-check equations and Modified Hammerstad roughness model.)

<a id="ref-11"></a>
**[11] S. Groiss, I. Bardi, O. Biro, K. Preis & K. R. Richter**, "Parameters of Lossy Cavity Resonators Calculated by the Finite Element Method," *IEEE Transactions on Magnetics*, vol. 32, no. 3, pp. 894–897, May 1996. (Modified Groiss exponential surface roughness correction.)

<a id="ref-12"></a>
**[12] P. G. Huray, S. Hall, S. Pytel, F. Oluwafemi, R. Mellitz, D. Hua & P. Ye**, "Fundamentals of a 3-D 'Snowball' Model for Surface Roughness Power Losses," *IEEE Workshop on Signal Propagation on Interconnects (SPI)*, pp. 121–124, May 2007; **P. G. Huray, O. Oluwafemi, J. Loyer, E. Bogatin & X. Ye**, "Impact of Copper Surface Texture on Loss: A Model That Works," *DesignCon*, Feb. 2010. (Huray Snowball surface roughness absorption model.)

<a id="ref-13"></a>
**[13] S. H. Hall, S. G. Pytel, P. G. Huray, D. Hua, A. Moonshiram, G. A. Brist & E. Sijercic**, "Multigigahertz Causal Transmission Line Modeling Methodology Using a 3-D Hemispherical Surface Roughness Approach," *IEEE Transactions on Microwave Theory and Techniques*, vol. 55, no. 12, pp. 2614–2624, Dec. 2007. (Hemispherical boss surface roughness model.)

<a id="ref-14"></a>
**[14] J. E. Bracken**, "A Causal Huray Model for Surface Roughness," *DesignCon*, Jan. 2012. (Causal complex Huray roughness model with distinct resistive and reactive factors $K_R, K_X$.)

<a id="ref-15"></a>
**[15] B. C. Wadell**, *Transmission Line Design Handbook*, Artech House, 1991; **E. Bogatin**, *Signal and Power Integrity — Simplified*, 3rd ed., Prentice Hall, 2018; **IPC-2141A**, *Design Guide for High-Speed Controlled Impedance Circuit Boards*, IPC, 2004. (Practical PCB transmission-line structures, coupled-pair formulas, and return-path discontinuity engineering.)

<a id="ref-16"></a>
**[16] H. A. Wheeler**, "Transmission-Line Properties of a Strip Line Between Parallel Planes," *IEEE Transactions on Microwave Theory and Techniques*, vol. 26, no. 11, pp. 866–876, Nov. 1978. (Centered thick-strip stripline closed-form cross-check formula.)

<a id="ref-17"></a>
**[17] G. H. Shortley & R. Weller**, "The Numerical Solution of Laplace's Equation," *Journal of Applied Physics*, vol. 9, no. 5, pp. 334–348, May 1938. (Axis-aligned irregular-boundary finite-difference wall coupling used for slanted trapezoidal copper walls.)

<a id="ref-18"></a>
**[18] R. P. Brent**, *Algorithms for Minimization Without Derivatives*, Prentice-Hall, 1973. (Safeguarded inverse-quadratic / secant / bisection root finding used for inverse width and gap synthesis.)
<!-- END:SOLVER_DEEP_DIVE -->

---

## Using the Field Solver in `x3`

- **Command Reference:** [`x3 impedance`](cli/commands/impedance.md) covers all board-profile, custom-stackup, trace-slicing (`--net`, `--diff-pair`, `--point`), frequency-sweep (`--freq-ghz`, `--sweep-freq`), JSON, and cross-section/profile SVG workflows.
- **Timing & DRC Integration:** [`x3 timing`](cli/commands/timing.md) and [`x3 drc`](cli/commands/drc.md) accept `--velocity-source field-solver` to replace closed-form analytic propagation velocity with 2D quasi-TEM field-solver delay; see the [3D Z-Stack Timing & Via-Stub Deep Dive](zstack_timing.md) for the full timing and stub-resonance model.
- **DRC & Tapeout Guidance:** See [PCB DRC, 3D Z-Stack Timing & Semantic Polygon Repour](drc_and_pour.md) for rule coverage, validation scope, and final sign-off expectations.
