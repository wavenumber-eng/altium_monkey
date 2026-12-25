# PCB DRC, 3D Z-Stack Timing & Semantic Polygon Repour (Experimental)

> **Experimental — First Release:** Headless PCB Design Rule Checking (`altium_monkey.drc`, `acr drc` / `x3 drc`), 3D Z-stack timing and via-stub analysis (`altium_monkey.timing`, `acr timing` / `x3 timing`), and semantic signal-layer polygon repour (`altium_monkey.pour`, `Fab.with_repour_polygons(True)`, `--repour`) are new in this release. Interfaces, diagnostic wording, and edge-case tolerances may evolve as additional rule families and performance optimizations land. Cached saved copper remains the default in `Fab` and CLI fabrication commands unless you opt in with `with_repour_polygons(True)` or `--repour`.

> [!WARNING]
> **Sign-Off & Tapeout Guidance:** `x3 drc` and `acr drc` are engineered as high-speed offline, interactive routing, CI, and agent-driven verification companions—ideal for rapid routing loops, batch regression checks, and automated design triage without opening Altium Designer. They do **not** cover every Altium Designer rule family (unsupported enabled rules are explicitly listed in `report.coverage.unsupported_rule_kinds`), and minor geometric or font-metric differences can occur on borderline features. **Always run Altium Designer's built-in Design Rule Checker before final design sign-off, fabrication release, and tapeout.**

`altium-monkey` provides an extensible PCB Design Rule Check (DRC) engine, a 3D Z-stack xSignal timing and via-stub engine, and a semantic polygon pour engine implemented across Python (`acr`) and the native binary (`x3`).

---

## 1. PCB Design Rule Check (`altium_monkey.drc`)

### Quick Start (Python)

```python
from altium_monkey import AltiumPcbDoc
from altium_monkey.drc import DrcOptions, run_drc

board = AltiumPcbDoc.from_file("board.PcbDoc")
report = run_drc(
    board,
    DrcOptions(
        enabled_rule_kinds=("Clearance", "ShortCircuit", "BoardOutlineClearance", "UnRoutedNet"),
        respect_board_drc_options=True,
        use_repoured_copper=False,  # Set True to check semantically repoured copper
    ),
)

print(f"Active violations: {report.active_violation_count}")
for v in report.violations:
    if not v.waived:
        print(f"[{v.rule_kind}] {v.rule_name}: {v.message}")
```

### Quick Start (CLI — Python `acr` and Native Rust `x3`)

```bash
# Run all 15 built-in DRC rules with colored CruncherUI summary output (violating rules only)
acr drc board.PcbDoc

# Include clean evaluated rules in the summary table and show every violation (no 25-row cap)
acr drc board.PcbDoc --show-passed --all

# Inspect the 15 built-in rule kinds or check which rules are enabled on a board (schema drc.rules.a0)
acr drc --list-rules
acr drc --list-rules board.PcbDoc --json

# Evaluate Length / MatchedLengths under true layer-to-layer Z-axis via delays (AOD-092)
acr drc board.PcbDoc --via-mode true-z --rules Length,MatchedLengths,BackDrilling

# Use the built-in 2D quasi-TEM field solver for delay velocity in native x3 drc
x3 drc board.PcbDoc --velocity-source field-solver --via-mode true-z --rules Length,MatchedLengths

# Force strict incomplete-connection checking (CHECKBADCONNECTIONS=TRUE) or exclude rules
acr drc board.PcbDoc --strict-connections --exclude-rules AcuteAngle

# Check semantically repoured signal-layer polygons and save structured JSON to disk
acr drc board.PcbDoc --repour -o out/drc_report.json

# Filter to specific rules and emit structured JSON on stdout (schema drc.cli.a0)
acr drc project.PrjPcb --rules Clearance,ShortCircuit,UnRoutedNet --json

# Honor the board's saved Design Rule Checker batch checkboxes and display waived entries
acr drc board.PcbDoc --batch-options --show-waived --no-fail
```

See the full CLI flag reference in [`acr drc`](cli/commands/drc.md). Both `acr drc` and native `x3 drc` share identical `CruncherUI` terminal formatting on `stderr`, clean `stdout` under `--json`, and identical `drc.cli.a0` / `drc.rules.a0` JSON payloads (with top-level `status`, `active_violation_count`, `waived_violation_count`, and `error_count` summary fields).

### Built-In Evaluators (15 Rule Families)

> [!IMPORTANT]
> **Setting Expectations:** All 15 built-in evaluators run identically in Python and Rust and are calibrated against Altium Designer 26 Batch DRC on real-world boards. Most geometric and electrical rules match Altium Designer directly on saved copper; physical approximations and rule-specific boundaries are listed in the table below. Enabled rules outside these 15 families are always reported in `report.coverage.unsupported_rule_kinds` rather than silently passed.

| Rule Kind | What It Checks | Parity Status & Known Caveats |
|---|---|---|
| `Width` | Track and arc trace widths against rule min/max limits (including per-layer V6-prefix overrides). | **Exact parity.** Differential-pair and polygon-owned traces are excluded to match Altium Designer. |
| `HoleSize` | Round, rectangular/square, and slotted drill hole sizes in absolute and percentage modes. | **Exact parity.** Evaluates both slot axes and percentage of minimum pad/via land width. |
| `HoleToHoleClearance` | Drill hole edge-to-edge spacing across overlapping Z-spans, honoring `allow_stacked_microvias`. | **Exact parity.** Checks same-net and no-net hole pairs across blind/buried/through spans. |
| `MinimumAnnularRing` | Annular ring width for plated pads and vias across their full drill span. | **Exact parity.** Excludes unplated holes and layers where unused pads are removed. |
| `UnpouredPolygon` | Shelved polygons and polygons marked modified (`COPPERINVALIDATE`) relative to their saved pour copper. | **Exact parity.** Auto-synthesizes the default rule on legacy boards that omit an explicit `UnpouredPolygon` record. |
| `NetAntennae` | Dead vias connected on fewer than two copper layers and dangling netted track/arc stubs. | **Exact parity.** Traces multi-segment dead-end branches and via-stub chains. |
| `BackDrilling` | Maximum residual via/PTH stub length (`MAXSTUBLENGTH`, `USETOPBACKDRILL`, `USEBOTTOMBACKDRILL`) on applied non-conflicting backdrills. | **Exact parity.** Skips un-backdrilled vias when no valid backdrill pass applies; rejected backdrill cut conflicts (`CONFLICT`) are surfaced in `acr timing` / `x3 timing`. |
| `UnRoutedNet` | 3D copper connectivity across signal layers, internal split planes, plated through/blind/buried holes, Net-Tie components, and shelved pours. | **Exact parity.** Supports strict incomplete-connection checking (`CHECKBADCONNECTIONS=TRUE`, off by default in Altium Designer). |
| `ShortCircuit` | Overlapping different-net copper and multi-layer hole barrels on the same layer, honoring `ALLOWED` rules and Net-Tie exemptions. | **Exact parity.** Evaluates copper `Text` using its oriented bounding rectangle. |
| `Clearance` | Copper-to-copper, hole-to-copper, board-cutout, and keepout clearance across `DifferentNets`, `SameNetOnly`, `AnyNet`, and `AdjacentLayers`. | **High parity.** Evaluates `Text` using its oriented bounding rectangle (uninstalled custom TrueType fonts fall back to stored bounding boxes, and large embedded icon fonts can show sub-0.2 mil GDI rounding differences). Degenerate zero-area folded split-plane slivers are omitted to preserve fabrication parity. |
| `BoardOutlineClearance` | Signal copper, holes, and active `Top Overlay` / `Bottom Overlay` silkscreen clearance to outer board edges and interior board cutouts. | **High parity.** Matches Altium Designer's polygonized `BoardRegions` contour, `0.002 mil` tolerance, component-owned cutout rules, and oriented `Text` bounding boxes; borderline silkscreen font-metric widths on custom/uninstalled fonts can differ slightly. |
| `Length` | Minimum and maximum routed signal/xSignal length or delay (`USEDELAYUNITS`), supporting `--via-mode altium\|true-z` and native `x3 drc --velocity-source`. | **High parity.** `--via-mode altium` matches Altium Designer 26 via accounting (`0.0 ps` in delay-unit mode when `Via.PropagationDelay == 0`, connected-layer span in length-unit mode); `--via-mode true-z` computes physical layer-to-layer Z-axis delay ([AOD-092](altium_output_differences.md#aod-092), [3D Z-Stack Timing Deep Dive](zstack_timing.md)). Native `x3 drc` also supports `--velocity-source field-solver` to evaluate delay velocity with the [2D quasi-TEM field solver](impedance_solver.md) instead of closed-form approximations (default `auto` uses saved profiles first, then analytic formulas). |
| `MatchedLengths` | Length or delay matching across nets, differential pairs (`CHECKNETSINDIFFPAIR`, `CHECKDIFFPAIRVSDIFFPAIR`), `xSignals` (`CHECKXSIGNALS`), and `TARGETSOURCENAME` / `PHASEMATCHING`. | **High parity.** Default `auto` mode uses saved `V9_TRACEIMPEDANCE*` tables when present or closed-form coated-microstrip/stripline equations otherwise; pass `x3 drc --velocity-source field-solver` to use the built-in [2D quasi-TEM field solver](impedance_solver.md) (including etched walls, conformal solder mask, and coplanar pours) for sub-picosecond delay parity. |
| `Creepage` | Board-cutout-aware 2D surface geodesic shortest path between different nets. | **High parity (exact 2D geodesic).** Exact 2D surface geodesic around board cutouts and unplated holes; can differ by ~0.25 mil from Altium Designer's 3D triangulated mesh near sharp corners. |
| `AcuteAngle` | Acute copper junctions at same-net track/track, track/arc, and track/pad connections. | **High parity.** Evaluates merged same-net copper contours with 1.0 mil short-edge filtering; minor differences can occur on round-endcap/teardrop fillets or exact-45-degree integer-grid rounding. |

### Coverage, Waivers & Custom Evaluators

- **Explicit coverage reporting:** Any enabled Altium rule whose kind is outside the 15 built-in evaluators (such as silkscreen/solder-mask sliver, impedance/differential-pair/return-path high-speed rules, placement/component clearance, or assembly/testpoint rules) is recorded in `report.coverage.unsupported_rule_kinds` rather than silently treated as passing. Rules whose scope queries cannot be evaluated are counted in `report.coverage.rules_passed_over` and described in `report.coverage.passed_over_notes`.
- **Saved waivers & batch options:** Violations matching saved `WaivedViolations` records are marked `waived=True`, counted separately (`report.waived_violation_count`, `summary.waived_count`), hidden from terminal output by default (pass `--show-waived` to print `[WAIVED]` entries; `--json` always includes both), and excluded from `active_violation_count` and CLI exit status. Enabling `respect_board_drc_options=True` (`--batch-options`) filters evaluation to the rule kinds enabled in the board's saved `Design Rule Checker Options6` batch checkboxes (`RULESETTOCHECK`). Passing `--strict-connections` (`DrcOptions.force_check_bad_connections=True`) enforces strict incomplete-connection checking on evaluated `UnRoutedNet` rules even when the board's rule record leaves `CHECKBADCONNECTIONS=FALSE`.
- **Custom rules:** Register custom evaluators by implementing `DrcRuleEvaluator` and calling `DrcEngine.with_defaults().register(my_evaluator)`.

### Validation & Testing Scope

To keep DRC findings trustworthy without hiding boundaries, the 15 built-in rule evaluators, scope-query parser, and semantic polygon repour engine are verified across two test suites:

- **Synthetic edge-case test boards:** Focused fixtures that exercise exact rule thresholds, clearance matrices, scope-query expressions, saved waivers, Net-Tie exemptions, blind/buried/microvia spans, rigid-flex substacks, backdrill cut conflicts, and degenerate geometry boundaries.
- **Real-world multi-layer production PCB designs:** Diverse multi-layer production boards cross-checked directly against native Altium Designer Batch DRC exports to validate violation parity, false-positive/false-negative behavior, and pour geometry across complex stackups and dense routing.

Every rule outside the 15 built-in evaluators remains explicitly surfaced in `report.coverage.unsupported_rule_kinds` so automation and engineers can see exact rule coverage before running final native Altium Designer sign-off DRC for tapeout.

---

## 2. Semantic Polygon Repour (`altium_monkey.pour` & `Fab.with_repour_polygons`)

By default, `Fab`, `FabView`, and CLI fabrication commands lower the cached poured copper stored inside the `.PcbDoc`. When working with modified, unpoured, or programmatically authored boards, you can opt in to semantic signal-layer polygon repour.

### Lowering Fabrication Outputs With Repoured Copper

```python
from altium_monkey import AltiumPcbDoc

board = AltiumPcbDoc.from_file("board.PcbDoc")
fab = board.fab().with_repour_polygons(True)

fab.to_gerbers().write("out/gerbers")
fab.to_odbpp().write("out/odbpp")
fab.to_ipc2581().write("out/ipc2581")
fab.to_svg().write("out/svg")
```

On the CLI, pass `--repour` to `acr drc`, `acr fab`, `acr gerbz`, `acr ipc2581`, `acr odbpp`, `acr pcb-svg`, or `acr toon` (and `x3 drc|fab|gerbz|ipc2581|odbpp|pcb-svg`).

### Direct Standalone Repour API

```python
from altium_monkey import AltiumPcbDoc
from altium_monkey.pour import PourOptions, repour_board

board = AltiumPcbDoc.from_file("board.PcbDoc")
result = repour_board(
    board,
    PourOptions(
        polygon_indices=None,        # Repour all active signal-layer polygons
        clip_to_board_outline=True,  # Clip to board outline / rigid-flex layer domains
    ),
)

for poly in result.polygons:
    print(poly.name, poly.layer_name, f"{poly.total_area_nm2 / 1e6:.2f} mm^2")
```

### Supported Pour Semantics & Boundaries

- **Pour order & styles:** Evaluates active (non-shelved, non-split-plane) signal-layer polygons in ascending `POURINDEX` order across solid, hatched (`90 Degree`, `45 Degree`, `Vertical`, `Horizontal`), and outline-only (`None`) styles.
- **Rules & obstacles:** Applies `Clearance`, `Creepage`, `BoardOutlineClearance`, `PolygonConnect` (direct, relief, no-connect, plus Altium Designer 26.12 unmatched zero-airgap relief fallback), polygon cutouts, board cutouts, keepouts, rigid-flex substack domains, higher-priority polygons, narrow-neck removal, small-island area removal, and dead-copper pruning.
- **True-arc (`ARCPOURMODE`) nuance:** In Rust, polygons with `arc_pour_mode=True` emit true circular-arc contours when no thermal relief spokes or narrow-neck removal apply; spoke-bearing or neck-eroded pours and Python repour emit non-circumscribed polygonal contours.
- **Calibration target:** Calibrated against Altium Designer 26.12's default CPU pour engine; optional GPU narrow-neck filleting can differ by sub-mil tolerances. Legacy `PolygonConnect` rules that omit `AIRGAPWIDTH` follow [AOD-091](altium_output_differences.md#aod-091).
- **Internal planes:** Internal power/ground planes continue to be lowered through the dedicated plane film rather than the signal-layer polygon pour engine.

---

## 3. 3D Z-Stack Timing, xSignals & Via-Stub Analysis (`altium_monkey.timing`)

`altium_monkey.timing` (`acr timing` / `x3 timing` on the CLI) traces 3D multi-hop copper routes across pads, series passives (`Board6` `PINPAIR*` xSignals), tracks, arcs, vias, regions, and rigid-flex substacks to report planar flight time, die/package pad delays (`Pads6` SubRecord 5 `PinPackageLength` / `PropagationDelay`), true layer-to-layer Z-axis via delays vs. Altium-compatible via accounting ([AOD-092](altium_output_differences.md#aod-092)), backdrill-aware residual stubs, and quarter-wave stub resonance (`f_qtr`). Native `x3 timing` also accepts `--velocity-source field-solver` to compute propagation delay from the [2D quasi-TEM field solver](impedance_solver.md). For complete physical derivations, worked stackup calculations, and primary references, see the [3D Z-Stack Timing & Via-Stub Deep Dive](zstack_timing.md).

### Quick Start (Python)

```python
from altium_monkey import AltiumPcbDoc
from altium_monkey.altium_pcb_enums import ViaTimingMode
from altium_monkey.timing import TimingOptions, analyze_timing

board = AltiumPcbDoc.from_file("board.PcbDoc")
report = analyze_timing(board, TimingOptions(via_mode=ViaTimingMode.COMPARE))

for sig in report.xsignals:
    print(
        f"{sig.name}: True-Z={sig.total_delay_true_z_ps:.2f} ps, "
        f"Altium={sig.total_delay_altium_ps:.2f} ps (delta={sig.delta_delay_ps:+.2f} ps), "
        f"max_stub={sig.max_stub_mm:.3f} mm"
    )
```

### CLI Selectors, Inventory & Back-Annotation (`acr timing` / `x3 timing`)

Both Python (`acr timing`) and native Rust (`x3 timing`) render colorized `CruncherUI` tables on `stderr` (with `--sort`, `--min-stub-mm`, `--limit` / `--all`, and `--no-color`) and support fast zero-trace inventory listing (`--list`, schema `timing.list.a0`), multi-value CSV selectors (`--xsignal`, `--class`, `--net-class`, `--net`, `--diff-pair`), differential-pair P/N skew tables, mode-dispatched JSON export (`-o report.json` or `--json`, schema `timing.cli.a0`), and `Vias6` back-annotation.

When `Via.PropagationDelay` is unset (`0`), Altium Designer 26's delay-unit calculator contributes `0.0 ps` for every via (omitting Z-axis flight time completely), while its length-unit calculator counts connected-layer Z span (or full barrel span for single-layer untraced vias; see [AOD-092](altium_output_differences.md#aod-092)). You can compute each routed signal via's exact layer-to-layer Z-axis delay and write it back into `Vias6` `PropagationDelay` (note that Altium scales saved via delays by `active_span / full_span` on partial-depth through-vias; see the [3D Z-Stack Timing & Via-Stub Deep Dive](zstack_timing.md)):

```bash
# List available xSignals, xSignal classes, net classes, and diff pairs without tracing
acr timing board.PcbDoc --list

# Compare True-Z vs. Altium-compatible timing for an xSignal class, net class, or diff pair
acr timing board.PcbDoc --via-mode compare --class SERDES_10G_LANE0
acr timing board.PcbDoc --net-class DDR4_DQ --sort delay -o out/ddr4_timing.json
acr timing board.PcbDoc --diff-pair PCIEC_TX0,PCIEC_RX0 --via-mode compare

# Write computed true-Z via delays directly into Vias6 PropagationDelay
acr timing board.PcbDoc --back-annotate-vias -o board_back_annotated.PcbDoc
```

See [3D Z-Stack Timing & Via-Stub Deep Dive](zstack_timing.md), [`acr timing`](cli/commands/timing.md), [AOD-092](altium_output_differences.md#aod-092), and the end-to-end 10-layer SerDes example [`pcbdoc_xsignals_zstack_timing`](../examples/pcbdoc_xsignals_zstack_timing/README.md).

See also [Impedance Field Solver Deep Dive](impedance_solver.md), [Fab & FabView](fab.md), and [Known Limitations](known_limitations.md).
