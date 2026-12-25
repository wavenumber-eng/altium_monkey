# `x3` Companion CLI (Standalone Native Windows CLI)

`x3` is the standalone native Rust companion CLI packaged alongside Agent Monkey
for **Windows x64** (`x3.exe` + a statically linked `/MT` `geometer.exe`
geometry companion and full `licenses/` third-party notices). It runs directly
against saved Altium Designer files on disk with **zero Python runtime
required** and without launching or blocking Altium's UI thread.

Agent Monkey prebuilt GitHub Release `.zip` packages bundle `x3.exe`,
`geometer.exe`, and `licenses/` directly under `tools\x3\`. Running
`install.ps1` copies them into `%LOCALAPPDATA%\AgentMonkey\bin\`, where Agent
Monkey automatically discovers `x3` and reports
`get_session.companion_tools.x3.available = true` right away — enabling fast
offline DRC, Z-stack timing, 2D impedance slicing, 3D exports, and Multi-Board
audits with zero separate download. Standalone CLI users can also invoke
`%LOCALAPPDATA%\AgentMonkey\bin\x3.exe` directly or copy `tools\x3\` from the
Agent Monkey release archive at
[Altium Monkey Releases](https://github.com/wavenumber-eng/altium_monkey/releases).

---

## Standalone Windows Bundle & Verification

Each Windows x64 `x3` release archive is self-contained:

- **`x3.exe`** — Native Rust CLI compiled with static CRT (`/MT`) and zero
  Python or `.NET` runtime dependencies.
- **`geometer.exe`** — Statically linked (`/MT`) sibling 3D CAD & HLR geometry
  engine invoked automatically by `x3 step`, `x3 glb`, `x3 pcb-layer-step`,
  `x3 pcb-svg` (3D HLR / `--preset toon`), and `x3 vdoc` (3D model projection).
  No separate `wn-geometer` install or `GEOMETER_EXE` setup is required when
  kept beside `x3.exe`.
- **`licenses/`** — Complete license and attribution notices for every compiled
  Rust crate and C++ geometry component (including LGPL-2.1 notices for
  Open CASCADE).
- **`.sha256` checksum** — Sibling archive digest for release verification.

```powershell
# Verify archive integrity against the sibling .sha256 digest
Get-FileHash .\x3-<version>-windows-x64-<commit>-<hash>.zip -Algorithm SHA256
Get-Content  .\x3-<version>-windows-x64-<commit>-<hash>.zip.sha256

# Verify installed binary version and embedded build metadata
x3 --version
x3 --build-info
```

### Global Root Options

Every command supports consistent root flags (human progress and `CruncherUI`
tables go to `stderr`; structured `--json` payloads go to `stdout`):

| Flag | Purpose |
| --- | --- |
| `-V`, `--version` | Print `x3` version and exit. |
| `--build-info` | Emit build metadata JSON (`altium_cruncher.native_build_info.a0`) and exit. |
| `--no-color` | Disable ANSI terminal colors and animated spinners globally. |
| `--quiet` | Suppress informational progress; print warnings and errors only. |
| `--verbose` | Emit debug-level command and parser diagnostics. |
| `--log-level <LEVEL>` | Set explicit log level (`debug`, `info`, `warning`, `error`, `critical`). |
| `-h`, `--help` | Print command help (`x3 --help` or `x3 <command> --help`). |

---

## Relationship to `altium-cruncher` (`acr`)

`x3` mirrors the Python `altium-cruncher` (`acr`) CLI closely so teams can check
one set of commented JSONC configuration files into their hardware repository
and run either tool with matching flags and JSON schemas:

- **Shared JSONC configs:** `fab.jsonc`, `vdoc.jsonc`, `board-3d.jsonc`,
  `pcb-layer-step.jsonc`, `pcb.svg.config` / `pcb-svg.jsonc`, and
  `mate.a0.jsonc`.
- **Native-only capabilities in `x3`:**
  - **`x3 impedance`** — Built-in 2D quasi-TEM finite-volume field solver,
    target-impedance width/gap synthesis, along-trace cross-section slicing,
    routed-trace parasitic capacitance, and wideband frequency sweeps.
  - **`x3 inspect mba`** — Headless `.MbaDoc` / `.PrjMbd` 3D assembly
    inspection (poses, mates, uncached STEP / `.xbf` cache cliff warnings)
    without opening or stalling Altium Designer.
  - **`--velocity-source field-solver`** on **`x3 timing`** and **`x3 drc`** —
    Computes per-layer propagation velocity directly with the 2D quasi-TEM field
    solver (extending Python `acr`'s `auto`, `profile`, and `analytic` modes).
- **Toon PCB illustrations:** In native `x3`, illustrated top/bottom PCB views
  run through **`x3 pcb-svg --preset toon`** (`--theme <NAME>`,
  `--side top|bottom|both`); Python `acr` also exposes a standalone `acr toon`
  shortcut.

---

## Complete Command Reference

Run `x3 <command> --help` for full option lists. Commands marked with auto
discovery inspect the current directory (and, where noted, immediate non-symlink
child directories) when `FILE` is omitted.

| Command | Usage Summary | Purpose |
| --- | --- | --- |
| `cad-inspect` | `x3 cad-inspect [OPTIONS] <FILES>...` | Inspect `.PcbLib`, `.SchLib`, `.IntLib`, `.SchDoc`, or `.PcbDoc` logical names, hashes, and parameters (`x3.cad_inspect/a0`). |
| `compile` | `x3 compile [INPUT.SchDoc\|PrjPcb\|PrjMbd] [-o FILE]` | Export a checked Compilation `c0` JSON product for a single board or multi-board system. |
| `design` *(aliases `design-review`, `dr`)* | `x3 design [INPUT] [-o DIR]` | Write a data-first Compilation `c0` review bundle (compilation JSON, schematic SVGs/Paint IR, PCB routing context, and diagnostics). |
| `drc` | `x3 drc [FILE] [--rules LIST] [--velocity-source SRC] [--json]` | Run headless PCB Design Rule Checks across 15 built-in rule families with optional semantic polygon repour (`drc.cli.a0`). |
| `extract` | `x3 extract [FILE] [-o DIR] [--split\|--combined]` | Extract `.SchDoc` symbols, `.PcbDoc` footprints, `.PrjPcb` libraries, or `.IntLib` sources. |
| `fab` | `x3 fab [FILE] [-o DIR] [--config fab.jsonc]` | Generate configured fabrication packages (Gerber X2/X1, NC drill, optional IPC-2581B and ODB++). |
| `footprint-inventory` | `x3 footprint-inventory <SOURCE> [--json]` | List extractable footprint groups from a `.PcbDoc`, `.PcbLib`, or `.IntLib` (`x3.footprint_inventory/a0`). |
| `gerbz` | `x3 gerbz [FILE] [-o DIR] [--x1] [--no-drill]` | Write Gerber and NC drill files only using `fab.jsonc`. |
| `glb` | `x3 glb [FILE] [-o DIR] [--compression draco] [--html]` | Export a populated PCB to binary glTF 2.0 (`.glb`) with baked PNG textures or 3D geometry and optional standalone HTML viewer. |
| `harvest-cad` | `x3 harvest-cad <SOURCE> --into-pcblib\|--into-schlib <TARGET>` | Selectively extract and merge footprints or symbols into target libraries with conflict policies and source tracking (`x3.harvest_cad/a0`). |
| `impedance` | `x3 impedance [BOARD \| --stackup FILE --layer NAME] [OPTIONS]` | **Native-only:** Solve controlled impedance with the 2D quasi-TEM field solver, synthesize trace width/gap, slice board traces, or audit profiles. |
| `inspect` | `x3 inspect <projects\|system-nets\|mba> [INPUT]` | Inspect board projects, compiled cross-board system nets, and (**native-only**) `.MbaDoc` 3D assemblies headlessly. |
| `ipc2581` | `x3 ipc2581 [FILE] [-o DIR] [--config fab.jsonc]` | Write an IPC-2581B (`.cvg`) fabrication package using `fab.jsonc`. |
| `json-dump` | `x3 json-dump [--tagged] <INPUT.SchDoc\|INPUT.SchLib>` | Dump schematic or symbol library source records as JSON. |
| `mate` | `x3 mate [init\|plan\|libs\|inspect\|run]` | Initialize, inspect, plan, or execute mating-board JSONC configs (`mate.a0.jsonc`) and Micro-STEP artifacts. |
| `odbpp` | `x3 odbpp [FILE] [-o DIR] [--units inch\|mm] [--archive tgz\|zip\|directory]` | Write an ODB++ fabrication package directly from a `.PcbDoc` or `.PrjPcb`. |
| `pcb-layer-step` | `x3 pcb-layer-step [FILE] --layer <LAYER> [-o DIR]` | Generate a colored Micro-STEP alignment model for one selected PCB layer (`pcb-layer-step.jsonc`). |
| `pcb-svg` | `x3 pcb-svg [FILE] [-o DIR] [--preset pcb-svg\|toon]` | Render PCB layers, virtual layers, composed views, toon 3D HLR illustrations, and `.PcbLib` footprints to SVG. |
| `refactor` | `x3 refactor <PROJECT> (--proposal FILE \| --field-map FILE) -o DIR [--apply]` | Preview or stage explicit schematic net/object renames into a fresh candidate tree without altering originals. |
| `sch-svg` | `x3 sch-svg [INPUT.SchDoc\|PrjPcb] [-o DIR]` | Render one SVG and diagnostic JSON per compiled schematic page (`altium_cruncher.schematic_svg_manifest.c0`). |
| `semantic-compile` | `x3 semantic-compile <summary\|compiled-json\|netlist-json\|design-json\|bom-json> <INPUT>` | Run semantic schematic compilation and export structured summaries, netlists, or BOM JSON. |
| `split` | `x3 split <INPUT.SchLib\|INPUT.PcbLib> [-o DIR]` | Split a multi-part `.SchLib` or `.PcbLib` into individual symbol or footprint libraries. |
| `step` | `x3 step [FILE] [-o DIR] [--step-schema ap242\|ap214]` | Export a populated PCB or embedded-board-array panel to AP242/AP214 STEP (`board-3d.jsonc`). |
| `timing` | `x3 timing [FILE] [--via-mode true-z\|altium\|compare] [--velocity-source SRC]` | Analyze 3D Z-stack xSignal/net flight time, diff-pair/class skew, via stubs, and optional `Vias6` true-Z back-annotation (`timing.cli.a0`). |
| `vdoc` *(aliases `virtual-doc`, `virtual_doc`)* | `x3 vdoc [FILE] [--config vdoc.jsonc] [--dry-run\|--clear]` | Bake or clear FabView virtual documentation layers onto mechanical layers (`MECHANICAL35..51` defaults) of a `.PcbDoc` or `.PcbLib`. |
| `version` | `x3 version` | Print `x3` version information and exit. |

---

## `x3 impedance` — 2D Quasi-TEM Field Solver & Board Trace Slicer

`x3 impedance` runs the built-in 2D finite-volume quasi-TEM field solver
directly on saved boards, `.stackupx` / `.stackup` / `stackup.json` files, or
routed copper nets. For the full mathematical formulation, cut-cell
discretization, complementary-energy capacitance bounds, loss physics, and
validation benchmarks, see the
[Impedance Field Solver Deep Dive](impedance-solver.md).

### Board Auto-Discovery & Inventory (`--list`)

When both `BOARD` and `--stackup` are omitted, `x3 impedance` automatically
discovers a `.PrjPcb` (resolving its `.PcbDoc` member) or `.PcbDoc` in the
current working directory, falling back to immediate non-symlink child
directories when the current directory has no board.

- **`x3 impedance --list`** (`impedance.list.a0`) inventories saved Altium
  impedance profiles, saved differential pairs, **inferred differential pairs**
  (automatically paired by `_P`/`_N`, `+`/`-`, and `_DP`/`_DN` naming patterns
  from routed nets), and routed nets.
- **`x3 impedance [BOARD]`** (`impedance.board.a0`) audits all saved impedance
  profiles on a `.PcbDoc`, `.PrjPcb`, or `.stackupx` (filterable with
  `--profile NAME`, `--layer NAME`, and `--substack NAME` for `.stackupx`). When a board has no
  saved impedance profiles, it automatically falls back to slicing saved and
  inferred differential pairs.

### Line Solving & Width/Gap Synthesis

Solve forward RLGC/impedance or synthesize trace width (`--solve width`,
default) or edge-to-edge gap (`--solve gap`) to hit `--target-ohm` against
either an explicit stackup file (`impedance.stackup.a0` JSON, Altium
`.stackupx` XML, or legacy V8 `.stackup`) or a board's embedded stackup
(`impedance.line.a0`):

```powershell
# Synthesize a 50 ohm top-layer trace directly on the auto-discovered board's embedded stackup
x3 impedance --layer "Top Layer" --target-ohm 50

# Synthesize a 50 ohm etched microstrip from a .stackupx and write a field-plot SVG
x3 impedance --stackup board.stackupx --layer "Top Layer" --target-ohm 50 --etch-factor 2.5 --svg microstrip_50ohm.svg

# Synthesize a 100 ohm edge-coupled differential pair (width for fixed 0.15 mm gap)
x3 impedance --stackup board.stackupx --layer "Top Layer" --target-ohm 100 --diff-gap-mm 0.15 --etch-factor 2.5 --svg diffpair_100ohm.svg

# Solve gap instead of width for a target differential impedance on a flex substack
x3 impedance --stackup rigid_flex.stackupx --substack Flex --layer "Mid-Layer 1" --width-mm 0.12 --target-ohm 90 --solve gap

# Run a wideband frequency sweep (comma list or start:stop:step, up to 200 points)
x3 impedance --stackup stackup.json --layer Top --width-mm 0.15 --sweep-freq 0.5:10:0.5 --json
```

![50 ohm microstrip cross-section with |E| heatmap, equipotential contours, and E-field streamlines](../assets/images/impedance_cli/microstrip_50ohm.svg)

*Synthesized trapezoidal top-layer microstrip (`W = 0.1223 mm`, `Z0 = 50.00 ohm`, `5.9745 ps/mm`) showing `|E|` intensity, equipotential contours (solid), and charge-weighted streamlines (dashed).*

![100 ohm edge-coupled differential pair cross-section showing odd-mode |E| field, equipotentials, and streamlines](../assets/images/impedance_cli/diffpair_100ohm.svg)

*Synthesized 100 ohm edge-coupled differential pair (`W = 0.1011 mm`, `gap = 0.1500 mm`, `Zdiff = 100.00 ohm`) with odd-mode dipole field lines bridging the gap and terminating on the return plane.*

### Along-Trace Slicing, Discontinuities & Parasitic Capacitance

Slice actual routed copper on a `.PcbDoc` to compute local cross-sections,
impedance profile `Z0(s)`, return-plane voids, coplanar pours, and cumulative
routed-trace parasitic capacitance (`routed_trace_copper_only`, excluding pads,
vias, teardrops, pin capacitance, and pours):

- **`--net NAME`** (`impedance.trace.a0`) — Slices stations every `--step-mm`
  (default `0.5 mm`) along a single-ended net and flags stations deviating by
  `>= --discontinuity-pct` (default `5%`) from nominal.
- **`--diff-pair NAME|all`** (`impedance.trace.a0` / `impedance.diff_pairs.a0`)
  — Matches saved Altium differential pairs first, then explicit `NET_P,NET_N`,
  then inferred `_P`/`_N`/`+`/`-`/`_DP`/`_DN` pairs. Pass `--diff-pair all` to
  sweep up to 24 saved and inferred differential pairs across the board.
- **`--point X,Y --layer NAME`** (`impedance.point.a0`) — Slices the trace
  nearest board user-origin `(X, Y)` mm on `NAME` at `--freq-ghz` (default
  `1.0 GHz`) and optionally exports a cross-section `--svg`.
- **`--repour`** — Semantically repours active signal-layer polygons before
  extracting coplanar ground and reference-plane copper.
- **`--sweep-freq LIST`** — Reuses the frequency-independent vacuum field
  across comma-separated GHz points or `start:stop:step` (up to 200 points;
  evaluates the nominal/median station in trace-slicing mode).

```powershell
# Slice a routed differential pair with polygon repour and export a Z0(s) + worst-station SVG
x3 impedance board.PcbDoc --diff-pair SERDES_TX --step-mm 0.4 --discontinuity-pct 5 --repour --svg slicer_discontinuity_demo.svg

# Sweep all saved and inferred differential pairs on the auto-discovered board
x3 impedance --diff-pair all --json

# Inspect a single trace cross-section at user-origin (42.5, -18.0) mm on Top at 5 GHz
x3 impedance board.PcbDoc --point 42.5,-18.0 --layer Top --freq-ghz 5.0 --svg slice.svg
```

![Along-trace Z0(s) impedance profile and worst-station plane-void cross-section inset for SERDES_TX](../assets/images/impedance_cli/slicer_discontinuity_demo.svg)

*Along-trace `Z0(s)` profile for a 6-layer `SERDES_TX` differential pair stepping through breakout, neck-down, nominal microstrip, a Layer 2 return-plane void (`124.57 ohm`), and a via transition into Layer 3 stripline, with the worst-station cross-section inset.*

---

## `x3 inspect mba` & Headless Multi-Board Analysis

Opening large `.PrjMbd` projects or 3D `.MbaDoc` assemblies inside Altium
Designer can stall Altium's STA UI thread for minutes—especially when repeated
**C0 board slots** lack shared OCCT `.xbf` tessellation caches and force
sequential re-parsing of ASCII STEP payloads. Use `x3` headlessly on saved
files **first** before opening heavy Multi-Board assemblies in Altium (see
[Multi-Board Design](multiboard.md) for live `.MbsDoc` review and safe
cross-board `refactor_net` workflows):

- **`x3 inspect projects [PROJECT]`** — Lists `.PrjMbd` and child `.PrjPcb`
  paths and file availability without compiling.
- **`x3 compile [INPUT.PrjMbd] [-o FILE]`** — Exports the full checked
  Compilation `c0` system JSON without loading any `.MbaDoc` 3D engine.
- **`x3 inspect system-nets [PROJECT.PrjMbd] [--template FILE] [--json FILE]`**
  — Compiles cross-board system connectivity, reports per-board net aliases, and
  optionally generates a blank CSV/JSON rename template for `x3 refactor`.
- **`x3 inspect mba [FILE.MbaDoc|PROJECT.PrjMbd] [--json] [-o FILE]`**
  *(native `x3` only, schema `altium_cruncher.mba_inspect.a0`)* — Reads `.MbaDoc`
  ZIP archives directly off-UI and reports the 3D engine family, archive size,
  assembly parts, poses (`mm`/deg), mates, embedded STEP vs. `.xbf`/`.c3d` cache
  health, repeated C0 board groups, and Altium UI stall-risk warnings.

```powershell
x3 inspect projects
x3 compile System.PrjMbd -o system_compilation.json
x3 inspect system-nets System.PrjMbd --json system_nets.json
x3 inspect mba Assembly.MbaDoc --json
x3 inspect mba System.PrjMbd --json
```

---

## `x3 timing` & `x3 drc` — 3D Z-Stack Timing, Via Stubs & Headless DRC

### 3D Z-Stack Timing & Via Stub Analysis (`x3 timing`)

`x3 timing` evaluates multi-hop xSignal flight time, standalone net delays,
net-class and differential-pair P/N skew, and plated barrel (via / TH pad) stub
resonance (`f_qtr`), emitting `timing.cli.a0` or `timing.list.a0` JSON:

- **Via Z-axis models (`--via-mode`):** Defaults to `true-z` (true
  layer-to-layer Z-axis propagation across dielectric plies); pass `altium` to
  match Altium's whole-via delay model or `compare` to inspect deltas side by
  side.
- **Velocity sources (`--velocity-source`):** `auto` (default: saved impedance
  profile, else analytic), `profile`, `analytic`, or native-only
  **`field-solver`** (computes per-layer propagation velocity directly with the
  2D quasi-TEM field solver).
- **Target filters & inventory:** `--list` prints xSignals, classes, and
  differential pairs without tracing; filter runs with `--xsignal`, `--class`,
  `--net-class`, `--net`, `--diff-pair`, `--include-nets`, `--stubs-only`,
  `--sort delay|length|stub|delta|name`, and `--min-stub-mm`.
- **True-Z via back-annotation (`--back-annotate-vias -o out.PcbDoc`):** Writes
  layer-to-layer Z-axis via delays (ps) into `Vias6` of a fresh destination
  `.PcbDoc`. Never write over a `.PcbDoc` that is currently open in Altium.

```powershell
x3 timing board.PcbDoc --list
x3 timing board.PcbDoc --via-mode compare --velocity-source field-solver --class DDR4_DQ --sort delay
x3 timing board.PcbDoc --diff-pair PCIE_TX0,PCIE_RX0 --json
x3 timing board.PcbDoc --stubs-only --min-stub-mm 0.25
x3 timing board.PcbDoc --back-annotate-vias -o board_true_z.PcbDoc
```

### Headless 15-Rule PCB DRC (`x3 drc`)

`x3 drc` evaluates 15 built-in PCB rule families directly from a saved `.PcbDoc`
or `.PrjPcb` (`Clearance`, `ShortCircuit`, `BoardOutlineClearance`,
`UnpouredPolygon`, `UnRoutedNet`, `Width`, `HoleSize`, `HoleToHoleClearance`,
`MinimumAnnularRing`, `AcuteAngle`, `NetAntennae`, `Creepage`, `Length`,
`MatchedLengths`, and `BackDrilling`) and explicitly lists any other board rule
kinds under `coverage.unsupported_rule_kinds` in `drc.cli.a0` JSON:

- Use `--list-rules` to inspect built-in rules and board-enabled counts
  (`drc.rules.a0`), and `--rules` / `--exclude-rules` to scope checks.
- Combine `--via-mode true-z` with native-only **`--velocity-source
  field-solver`** for field-solver-backed `Length` and `MatchedLengths` delay
  checking.
- Pass `--repour` to semantically repour active signal-layer polygons before
  checking, `--batch-options` to honor saved Altium batch DRC checkboxes,
  `--strict-connections` to enforce `CHECKBADCONNECTIONS=TRUE` on
  `UnRoutedNet`, `--show-passed` / `--show-waived` to expand terminal tables,
  and `--no-fail` to exit `0` even when active violations are found (default
  exit code `1` on violations, `2` on invalid CLI args).

```powershell
x3 drc --list-rules board.PcbDoc
x3 drc board.PcbDoc --repour --velocity-source field-solver --via-mode true-z --json
x3 drc project.PrjPcb --rules Clearance,ShortCircuit,UnRoutedNet --strict-connections --no-fail
```

> [!WARNING]
> **Tapeout Sign-Off Reminder:** `x3 drc` is a fast offline, routing-loop, and
> CI companion covering 15 core rule families. Always run **Altium Designer's
> built-in Design Rule Checker** (live via `run_drc` or in the Altium UI) before
> final design sign-off and fabrication release.

---

## 3D CAD, Fabrication & Visualization (`glb`, `step`, `odbpp`, `fab`, `pcb-svg`, `vdoc`)

Because the standalone Windows `x3` archive ships with a statically linked `/MT`
**`geometer.exe`** beside `x3.exe`, all 3D geometry and HLR projection workflows
work immediately with no extra installation:

- **`x3 glb` & `x3 step`** *(config: `board-3d.jsonc`, starter via
  `--write-config board-3d.jsonc`)* — Export populated boards and
  embedded-board-array panels to glTF 2.0 (`.glb`) or AP242/AP214 STEP
  (`.step`). `geometer.exe` handles STEP assembly merging, 3D component body
  tessellation, baked PNG face textures (`--surface-mode texture|geometry` and
  `--texture-ppm` / `--texture-ppi` on `glb`), Google Draco compression
  (`--compression draco` on `glb`), and standalone single-file Three.js viewers
  (`--html` on `glb`). Control copper, polygons, `--via-barrels`, `--drills cut|none`,
  `--designators`, `--mask-color`, `--mask-opacity`, and
  `--exclude-component-model <PATTERN>`.
- **`x3 pcb-layer-step`** *(config: `pcb-layer-step.jsonc`)* — Generates colored
  single-layer Micro-STEP alignment models for fixtures and mechanical check
  fits.
- **`x3 fab`, `x3 gerbz`, `x3 ipc2581`, `x3 odbpp`** *(config: `fab.jsonc`,
  starter via `--init-config`)* — Generate Gerber X2/X1, NC drill, IPC-2581B
  (`.cvg`), and ODB++ (`.tgz`, `.zip`, or unpacked directory;
  `--units inch|mm`, `--plane-mode positive|negative`, `--variant`, `--repour`,
  `--json`).
- **`x3 pcb-svg` (including `--preset toon`)** *(config: `pcb.svg.config` /
  `pcb-svg.jsonc`)* — Renders physical layers, virtual fab layers, composed
  views, and `.PcbLib` footprints to SVG. Pass **`--preset toon`** (with
  `--theme <NAME>` and `--side top|bottom|both`) to invoke `geometer.exe`'s fast
  3D hidden-line-removal (HLR) engine for illustrated top/bottom PCB assembly
  drawings.
- **`x3 vdoc`** *(config: `vdoc.jsonc`, starter via `--init-config`)* —
  Computes FabView virtual layers (`CUTOUTS`, `PIN1_*`, `DIODES_*`,
  `ASSEMBLY_*`, `PAD_LABELS_*`) using `geometer.exe` HLR projections and bakes
  them onto safe high mechanical layers (`MECHANICAL35..51` defaults, above
  `M1..M32`) with automatic `.bak` backups, collision refusal unless `--force`,
  `--dry-run` planning, and `--clear` cleanup.

```powershell
# Textured Draco GLB with an embedded standalone Three.js HTML viewer
x3 glb board.PcbDoc --compression draco --html -o out/glb

# Mechanical CAD AP242 STEP excluding shield cans
x3 step board.PcbDoc --exclude-component-model "SH*" -o out/step

# ODB++ metric package and full fab outputs
x3 odbpp board.PcbDoc --units mm --archive zip --json -o out/odbpp
x3 fab project.PrjPcb --config fab.jsonc --ipc2581 --odbpp -o out/fab

# Fast 3D HLR toon PCB illustrations via bundled geometer.exe
x3 pcb-svg board.PcbDoc --preset toon --side both -o out/toon

# Preview and bake FabView virtual layers to a copy of the board
x3 vdoc board.PcbDoc --dry-run
x3 vdoc board.PcbDoc -o out/board_vdoc.PcbDoc
```

---

## When to Use `x3` vs. Live Agent Monkey MCP

| Workflow | Use `x3` (Offline Native CLI) | Use Agent Monkey (Live MCP inside `X2.exe`) |
| --- | --- | --- |
| **Unsaved in-memory edits, wiring, placement, Ctrl+Z Undo** | No — `x3` reads saved files on disk only. | **Yes** — `query_objects`, `create_objects`, `update_objects`, `delete_objects`, `route_assist`, `repour_polygons`. |
| **Routed-trace impedance slicing `Z0(s)`, plane-void detection, parasitic trace C (pF), SVG field plots** | **Yes** — `x3 impedance --net / --diff-pair / --point / --svg` (2D quasi-TEM field solver). | Use live Simbeor `evaluate_impedance` for unsaved stackup experiments or `manage_layer_stack` to edit the live Layer Stack Manager. |
| **3D Z-stack timing, multi-hop xSignals, via-stub resonance & true-Z comparison** | **Yes** — `x3 timing --via-mode compare --velocity-source field-solver`. | Use `get_routing_context` for live unsaved P/N lengths and routing rules. |
| **Fast headless batch DRC & CI checks** | **Yes** — `x3 drc --repour --velocity-source field-solver --json`. | Use `run_drc` for live unsaved boards and **Altium's full DRC** for final tapeout sign-off. |
| **Multi-Board (`.PrjMbd` / `.MbaDoc`) inspection without UI stalls** | **Yes (run first)** — `x3 inspect projects`, `x3 compile`, `x3 inspect system-nets`, `x3 inspect mba`. | Use `get_multiboard_system` for live `.MbsDoc` review, `refactor_net` for Undo-safe cross-board renames, and `manage_multiboard_assembly` only on an already-open `.MbaDoc`. |
| **Standalone 3D STEP/GLB, ODB++, Gerber/IPC-2581, toon SVGs, or `vdoc` baking** | **Yes** — `x3 glb`, `x3 step`, `x3 fab`, `x3 odbpp`, `x3 pcb-svg --preset toon`, `x3 vdoc`. | Use `create_outjob` / `run_outjob` when you specifically need Altium's native OutJob exporters or live unsaved outputs. |
| **Interactive Altium cross-probing, visual screenshots & WebView reports** | Generate JSON/SVGs offline to feed into reports. | **Yes** — `capture_view`, `open_report`, `open_webview`, `show_objects`, `post_message`. |

> [!IMPORTANT]
> **Concurrency Rule:** Never run file-writing `x3` commands (`x3 vdoc` in-place
> or `x3 timing --back-annotate-vias`) onto a `.PcbDoc` that is currently open
> in Altium Designer — write to a separate `-o` output path or close the
> document in Altium first. Read-only `x3` commands (`impedance`, `timing`,
> `drc`, `inspect`, `compile`, `glb`, `step`, `fab`, `odbpp`, `pcb-svg`) are
> always safe on saved files; call `save_documents` first if `x3` needs to see
> unsaved in-memory edits.
