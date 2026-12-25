# Known Limitations & Release Boundaries

This page summarizes the current support boundaries, known limitations, and
experimental surfaces for `altium-monkey`, `altium-cruncher` (`acr`), the
standalone native CLI (`x3`), and Agent Monkey for Altium Designer. For
fabrication output differences against Altium Designer, see the
[Altium Output Differences (AOD)](altium_output_differences.md) register.

## File Format Support Matrix

| Format | Read | Write / Author | Notes |
| --- | --- | --- | --- |
| `.SchDoc` | Yes | Yes | Full `ObjectCollection` authoring, mutation, and Paint IR A0 SVG/PNG rendering |
| `.SchLib` | Yes | Yes | Symbol authoring, splitting, merging, extraction, and Paint IR SVG/PNG |
| `.PcbDoc` | Yes | Yes | Binary OLE `.PcbDoc` only (ASCII `.PcbDoc` is out of scope and refused); helper-oriented authoring (`add_*`, xSignals, pad/via delays), Fab/FabView manufacturing outputs, whole-board 3D STEP/GLB (`acr`/`x3 step`, `glb`), Micro-STEP (`acr`/`x3 pcb-layer-step`), experimental 15-rule PCB DRC (`acr`/`x3 drc`), experimental 3D Z-stack timing & via-stub analysis (`acr`/`x3 timing`), experimental native-only 2D quasi-TEM controlled-impedance solver & trace slicer (`x3 impedance`), opt-in experimental semantic polygon repour (`--repour`), virtual-layer baking (`acr`/`x3 vdoc`) |
| `.PcbLib` | Yes | Yes | Footprint authoring, splitting, merging, primitive removal (`remove_primitive`), custom pads, 3D models, embedded fonts, SVG rendering, and virtual-layer baking (`acr`/`x3 vdoc`) |
| `.PrjPcb` | Yes | Yes | Parameters, variants, reachability, class generation, project creation (`AltiumPrjPcbBuilder`), OutJob handle; ignores transient `.PrjPcbStructure` cache during load/compilation; `add_variant(...)` creates empty headers only |
| `.IntLib` | Yes | Yes | Extraction (with source-stream fallback) and transactional authoring via `AltiumIntLib.create_from_libraries(...)` (requires at least one `.SchLib`; `PCBLIB` models only, no separate `PCB3DLib`); see [IntLib](intlib.md) |
| `.OutJob` | Yes | Yes | INI parsing/authoring (`AltiumOutJob`); execution requires Windows + local `X2.EXE` (see below) |
| `.PCBDwf` | Experimental | Experimental | Blank drawings, notes, text, pictures, and board-assembly artwork; Python-only, reads raw XML and legacy LZ4, writes raw XML only (`compression="lz4"` raises `NotImplementedError`); full rendering out of scope; see [Draftsman](draftsman.md) |
| `.PrjMbd` / `.MbsDoc` | Experimental | No | Read-only Multi-Board Systems netlists, `AltiumSystem` C0 compilation, and scoped graphics; no `.MbsDoc` drawing rendering or `.PrjHar`/`.WirDoc`/`.LdrDoc`/`.HarDwf`/`.MbDwf` sub-project parsing; see [Multi-Board Systems](multiboard.md) |
| `.MbaDoc` | Experimental | Part poses | Read physical assembly metadata, transforms, mates, lazy component/STEP assets, and write targeted part poses by source UID (`AltiumMbaDoc`, `MbaTransform`); 3D mesh decoding, part insertion/deletion, and mate authoring/solving are out of scope; writes verified on C3D 2.3 (OCC 3.0 write round-trips unverified); see [Multi-Board Systems](multiboard.md) |

## API Shape & Mutation Boundaries

- **PcbDoc vs. SchDoc object model:** `AltiumSchDoc` and `AltiumSymbol` expose
  live `ObjectCollection` containers with `add_object(...)`,
  `insert_object(...)`, and `remove_object(...)`. `AltiumPcbDoc` and
  `AltiumPcbFootprint` remain helper-oriented (`add_*` methods plus typed record
  lists such as `pcbdoc.tracks`, `pcbdoc.pads`, `pcbdoc.vias`, and
  `pcbdoc.components`).
- **Generic PcbDoc deletion:** `AltiumPcbFootprint` exposes
  `remove_primitive(...)` and `remove_primitives(...)` for `.PcbLib` authoring,
  while `AltiumPcbDoc` does not yet expose a public generic object-deletion API;
  direct record-list mutation should be treated as advanced usage. See
  [Core API Patterns](api_patterns/index.md).
- **PCB layer-stack & mechanical-kind authoring:** Arbitrary in-place
  layer-stack editing of already-loaded `.PcbDoc` files is not yet part of the
  public writer contract (use `PcbDocBuilder.set_layer_stack_document(...)` for
  new rigid or rigid-flex boards). `LayerKindMapping/Data` mechanical-kind
  codecs cover `MECHANICAL1..32` (ordinary primitive authoring covers
  `MECHANICAL1..53`), V7-only signal layers (`MID31..MID126`) remain disallowed in
  `.PcbLib`, and `AltiumPcbLib.embedded_asset_inventory()` reports
  `Library/EmbeddedFonts` as opaque summaries.
- **SchLib `symbol.parameters` includes designator:** In Python,
  `symbol.parameters` includes the `AltiumSchDesignator` record alongside user
  parameters. Filter it out when clearing/rewriting user parameters; see
  [SchLib](schlib.md).

## Variants & Compiled Designs

- **Variant semantics:** Project variant processing supports Not-Fitted (DNP)
  handling (matched by `UniqueId`) and parameter overrides. Alternate fitted
  component replacement is not yet applied semantically.
- **Compiled design contracts (`design.b0` vs. C0):** `AltiumDesign.to_json()`
  (`altium_monkey.design.b0`) and `AltiumCompiledSchematicGraph`
  (`altium_monkey.compiled_schematic_graph.a0`), previously slated for removal
  in `2026.12.25`, remain **retained and deprecated** in `2026.12.25` to give
  downstream consumers additional migration time (with opt-in compile metadata
  via `include_compile_metadata=True`). New consumers should use the checked C0
  surface (`AltiumCompilation` / `AltiumCompiledView`, `compilation.c0` /
  `compiled_view.c0`) for strict recursive electrical membership, Net Tie
  bridges, authored field-impact tracing, and Paint IR occurrence bindings. See
  [AltiumDesign & Compiled Design](altium_design.md).
- **Multi-channel physical pages:** Rich consumers of repeated hierarchical
  channels should select pages by page occurrence ID from
  `compiled_schematic_graph` rather than assuming one source SVG ID maps to one
  physical component.

## Fabrication & Rendering Boundaries

- **Fabrication outputs on `FabView`:** Gerber X2/X1, NC Drill, IPC-2581B
  (including `<Bom>`/`<Avl>` and documentation layers), **ODB++**
  (see [ODB++](odbpp.md)), PCB/footprint SVGs, Pick & Place, and PCB
  BOM all lower through `Fab` / `FabView` across Python (`altium-monkey` /
  `acr`) and the standalone native `x3` CLI. The `unconnected_inner_lands="omit"`
  option is reserved and not yet enabled (`"draw"` is the default). On embedded
  board array panels, `FabView` honors `TRANSMITLAYERS` and (on flattened
  outputs) `TRANSMITPARAMETERS`; `TRANSMITDRILLTABLE`, `TRANSMITBOARDSHAPE`,
  `TRANSMITDIMENSIONS`, and `TRANSMITLAYERSTACKTABLE` are preserved in the
  record API without affecting lowered fabrication artwork.
- **Whole-board 3D STEP & GLB (`acr`/`x3 step`, `glb`):** Populated STEP
  assemblies, instanced embedded-board-array panels, GLB exports (textured or
  geometry mode, Draco compression), and `C0` chained circular-arc HLR outlines
  require `wn-geometer==2026.12.9` (for standalone `x3.exe`, place the matching
  `geometer` binary beside `x3.exe`, install `wn-geometer==2026.12.9`, or set
  `GEOMETER_EXE`; single-board bare STEP exports with
  `--no-component-models --no-board-models` run without launching `geometer`).
  Countersunk holes retain their cylindrical bore and emit a warning omitting
  the conical recess; missing or cyclic panel child `.PcbDoc` files warn and
  fall back to flattened panel geometry. `inner_copper` and `via_barrels`
  default to off in both STEP and GLB (`designators` defaults to off in STEP
  and on in GLB). Draco-compressed GLBs (`--compression draco`) require a
  matching Three.js `DRACOLoader` in custom web viewers. See
  [Whole-Board STEP and GLB](cli/fab.md#whole-board-step-and-glb).
- **Virtual-layer mechanical baking (`vdoc`):** `designator_mode="native_text"`
  is limited to `MECHANICAL1..16` (1-byte legacy `Texts6` layer storage);
  extended mechanical layers `MECHANICAL17..53` (including the safe `vdoc`
  defaults `MECHANICAL35..51`) require `designator_mode="strokes"`.
- **Schematic Paint IR SVG fallback font embedding:** By default,
  `schdoc.to_svg(options=SchPaintSvgOptions())` emits compact SVG `<text>`
  elements. Pass `text_mode="paths"` to outline text when target viewers lack
  the selected font. `embed_bundled_fallback_fonts=True` is unsupported in Paint
  IR SVG.
- **Headless Linux & `skia-python` lazy loading:** `import altium_monkey` and
  standard `<text>` SVG, Gerber, NC Drill, IPC-2581B, ODB++, DRC, timing,
  STEP/GLB, BOM, PnP, and `acr vdoc` workflows run on headless Linux without GPU
  or Mesa libraries (`skia` is loaded lazily). Direct PNG rasterization
  (`to_paint_png` / `SkiaRasterSurface`), `text_mode="paths"` (default
  `harfbuzz` backend), and schematics containing embedded SVG image resources
  require system EGL/GL runtime libraries on Linux (for example `libegl1` and
  `libgl1`). The optional `gdiplus` SVG/PNG text backends are Windows-only.
- **Cross-platform fonts:** On Linux and macOS, common Windows fonts (Arial,
  Times New Roman, Courier New) substitute bundled open-source metric equivalents
  (Arimo, Tinos, Cousine). Supply custom font paths via `ALTIUM_FONT_DIRS` for
  Schematic Paint IR rendering, or via `board.fab(fonts={"files": ...,
  "folders": ...})` for PCB fabrication outputs (PCB rendering reads no
  environment variables). See [Text & Font Rendering](fonts.md).

## PCB DRC, 3D Z-Stack Timing, Controlled Impedance & Semantic Polygon Repour Boundaries (Experimental — First Release)

- **Headless PCB DRC (15 built-in rule families):** `altium_monkey.drc`,
  `acr drc` / `altium-cruncher drc`, and `x3 drc` are an **experimental first
  release** covering 15 built-in evaluators: `Clearance` (copper-to-copper,
  hole-to-copper, board cutouts, keepouts, oriented `Text` bounding boxes,
  `DifferentNets`, `SameNetOnly`, `AnyNet`, and `AdjacentLayers`),
  `ShortCircuit` (Net-Tie exemptions, multi-layer hole barrels, oriented `Text`
  bounding boxes, and `ALLOWED` rules), `BoardOutlineClearance` (signal copper,
  holes, active overlay silkscreen, polygonized `BoardRegions` contours, and
  oriented `Text` bounding boxes), `UnpouredPolygon`, `UnRoutedNet` (3D copper
  connectivity including `--strict-connections` / `CHECKBADCONNECTIONS=TRUE`
  incomplete-connection checking, which is off by default in Altium Designer),
  `Width`, `HoleSize`, `HoleToHoleClearance`, `MinimumAnnularRing`,
  `AcuteAngle`, `NetAntennae`, `Creepage`, `Length`, `MatchedLengths`
  (`CHECKXSIGNALS`, `CHECKNETSINDIFFPAIR`, `CHECKDIFFPAIRVSDIFFPAIR`,
  `CHECKOTHERS`, `TARGETSOURCENAME`, `PHASEMATCHING`, `--via-mode
  altium|true-z`), and `BackDrilling` (residual stub length and active-layer cut
  conflicts). Saved `WaivedViolations` and saved batch rule checkboxes
  (`--batch-options` / `RULESETTOCHECK`) are honored. Known physical and
  geometric boundaries (analytical microstrip velocity vs. a 2D field solver on
  borderline `MatchedLengths` when using default `auto`/`analytic` velocity in
  Python `acr drc` or `x3 drc` — pass `x3 drc --velocity-source field-solver` to
  use the built-in 2D quasi-TEM solver — exact 2D geodesic vs. ~0.25 mil 3D mesh
  offset on `Creepage`, round-endcap/grid fillets on `AcuteAngle`,
  uninstalled/embedded custom TrueType font rounding on `Text` bounding boxes,
  and omitted degenerate zero-area split-plane slivers) are documented per rule
  in [PCB DRC, 3D Z-Stack Timing & Semantic Polygon Repour](drc_and_pour.md).
  **Sign-off & tapeout caveat:** `acr drc` and `x3 drc` are high-speed
  interactive-routing, CI, and agent verification companions — **always run
  Altium Designer's built-in Design Rule Checker before final design sign-off,
  fabrication release, and tapeout**. Enabled rules outside the 15 built-in
  families (silkscreen/solder-mask sliver and clearance,
  impedance/differential-pair/return-path/parallel-segment high-speed rules,
  placement/component clearance, assembly, testpoint, and SMT) are reported in
  `DrcCoverage.unsupported_rule_kinds` (and unevaluable scope queries in
  `DrcCoverage.rules_passed_over` / `passed_over_notes`) rather than silently
  treated as passing; custom evaluators can be registered in Python via
  `DrcEngine.register(...)`.
- **3D Z-stack timing & via-stub analysis:** `altium_monkey.timing`,
  `acr timing` / `altium-cruncher timing`, and `x3 timing` trace multi-hop
  copper routes and compute planar and vertical Z-axis flight time using
  board-saved `V9_TRACEIMPEDANCE*` propagation velocities when present,
  calibrated closed-form coated-microstrip / stripline equations otherwise, or
  (in native `x3 timing` only) the built-in 2D quasi-TEM field solver via
  `--velocity-source field-solver` (each layer segment reports its velocity
  source in `velocity_provenance`; 3D full-wave electromagnetic solving is out of scope). True
  layer-to-layer via Z-delay (`--via-mode true-z`, default in `timing`)
  intentionally diverges from Altium Designer
  ([AOD-092](altium_output_differences.md#aod-092)), which contributes `0.0 ps`
  in delay-unit mode when `Via.PropagationDelay` is unset (`0`) and counts
  connected-layer Z span (or full barrel span for single-layer connections) in
  length-unit mode. `--via-mode altium` (default in `drc`) reproduces Altium
  Designer's behavior, `--via-mode compare` reports both side by side, and
  `--back-annotate-vias` writes computed true-Z delays into `Vias6`
  `PropagationDelay`. See the
  [3D Z-Stack Timing & Via-Stub Deep Dive](zstack_timing.md) for equations,
  proportional back-annotation scaling details, and 3D full-wave EM escalation
  boundaries.
- **2D quasi-TEM controlled-impedance solver & trace slicer (native `x3` only):**
  `x3 impedance` (and `--velocity-source field-solver` on `x3 drc` / `x3 timing`)
  is an **experimental first release** available in the standalone native `x3`
  binary only (not exposed in Python `altium-monkey` or `acr`).
  It is a 2D quasi-TEM solver modeling at most two equal-width traces on one
  copper ply (single-ended or edge-coupled differential pair); 3+ trace
  buses/crosstalk matrices, broadside-coupled pairs, higher-order/radiation
  modes, glass-weave skew, and 3D discontinuities (via transitions, backdrill
  stubs, connector launches, bends) are out of scope. Along-trace parasitic
  capacitance (`total_c_pf`, scope `routed_trace_copper_only`) integrates routed
  trace copper only and explicitly excludes component pads, via barrels/antipads,
  teardrops, IC pin capacitance, and pours. Plan for a ~2% uncertainty budget on
  solder-mask-coated outer layers; etched-trace resistance and thin-copper
  (`t < 2δ`) loss are estimates; asymmetric differential-pair slots/coplanar
  grounds do not compute mode conversion (`Scd21`/`Sdc21`); `--sweep-freq` is
  capped at 200 points in `0.0001–1000 GHz`; and lossy dielectrics require
  `f_ref` in `[100 kHz, 1 THz]` with `ε_r(f) ≥ 1.0`. See
  [2D Quasi-TEM Impedance Solver Deep Dive](impedance_solver.md) and
  [`x3 impedance`](cli/commands/impedance.md).
- **Semantic polygon repour (opt-in):** `altium_monkey.pour`,
  `Fab.with_repour_polygons(True)`, and CLI `--repour` (`acr` and `x3`) are an
  **experimental first release**; cached saved polygon copper remains the
  default unless you opt in. Repour supports active signal-layer solid, hatched
  (`90 Degree`, `45 Degree`, `Vertical`, `Horizontal`), and outline-only (`None`)
  polygons in ascending `POURINDEX` order. Internal power/ground planes continue
  to lower through the dedicated plane film (not the signal-layer pour engine),
  and whole-board 3D exports (`step`/`glb`) use cached saved copper. In the
  native `x3` CLI, `ARCPOURMODE` true circular-arc contours are emitted when no
  thermal relief spokes or narrow-neck removal apply; spoke-bearing or
  neck-eroded pours and Python repour emit non-circumscribed polygonal contours.
  Repour is calibrated against Altium Designer 26.12's default CPU pour engine;
  optional GPU narrow-neck filleting can differ by sub-mil tolerances. Legacy
  `PolygonConnect` rules that omit `AIRGAPWIDTH` follow
  [AOD-091](altium_output_differences.md#aod-091). See
  [PCB DRC, 3D Z-Stack Timing & Semantic Polygon Repour](drc_and_pour.md).

## CLI (`acr` / `x3`) & Agent Monkey Release Boundaries

- **Standalone native CLI (`x3.exe`) — Windows `x64` only:**
  Prebuilt zero-Python `x3.exe` release archives are distributed for **Windows
  `x64` (`windows-x64`) only** (macOS and Linux users run the
  cross-platform Python `altium-cruncher` wheel, `acr`). Of the 45 documented
  public CLI commands, 22 are available natively in `x3` (21 shared with `acr`
  plus native-only `x3 impedance`); Python-only commands (`bom`, `pnp`, `jlc`,
  `toon`, `mco`, `clean`, `merge`, `libraries`, `easyeda-import`, `variants`,
  `notes`, `sch-ir`, `svg`, `megamaid`, and desktop `launch`/`ad`/`outjob`/
  `installs`/`profiles`) remain in `acr`. See the **Runtime** column in the
  [Full Command Reference](cli/commands.md) and
  [Installation & Packages](install.md#standalone-native-cli-x3).
- **`viz` excluded from prebuilt releases:** The experimental `viz` command is
  disabled by default and excluded from the prebuilt
  `x3.exe` binary and public CLI docs.
- **Agent Monkey (`extensions/agent-monkey/`):** Windows `x64`
  only, requiring desktop Altium Designer (or Altium Designer Develop)
  **`24.10.1` or later** across three runtime packages matched to `X2.exe`'s
  .NET runtime: `net6.0` (`24.10.1`–`25.x`), `net8.0` (`26.1.1`–`26.11.x`), and
  `net10.0` (`26.12.2+`). Earlier `.NET Framework 4.8` releases (`24.0`–`24.7`
  and `23.x`) are automatically skipped by `install.ps1`. Prebuilt packages ship
  a standalone NativeAOT `agent-monkey-bridge.exe` (no separate `.NET` runtime
  prerequisite). Altium must be closed during installation and launched at least
  once beforehand so its user profile exists. The server binds loopback-only
  (`127.0.0.1:8770`), serializes all operations on Altium's UI thread, and
  returns `altium_busy` while a modal dialog is open.

## Desktop Altium (`X2.EXE`) & OutJob Automation

Prefer headless `board.fab()` whenever possible. `prj.outjob().run(...)` drives
local Windows Altium Designer through its legacy scripting API and carries
inherent desktop-automation constraints:

- **Scope:** Verified for folder-based `GeneratedFiles` manufacturing outputs
  (Gerber, NC Drill, ODB++, IPC-2581, and some netlists). PDF/Publish
  containers, schematic/PCB prints, Draftsman prints, and mixed-media OutJobs
  are not reliably supported; use Altium's OutJob editor or Project Releaser for
  those containers.
- **Project membership:** The `.OutJob` must be a registered `[DocumentN]`
  member of the `.PrjPcb`. When running inside a disposable project copy, pass
  `stage_outjob_copy=False`.
- **Artifact verification:** `OutJobRunResult.success == True` only confirms the
  runner script finished without a script exception; automation must explicitly
  check that every expected output file was created.

See [Launcher & OutJobs](launcher_outjob.md) for the full operational details
and tracked reports ([#33](https://github.com/wavenumber-eng/altium_monkey/issues/33),
[#34](https://github.com/wavenumber-eng/altium_monkey/issues/34),
[#61](https://github.com/wavenumber-eng/altium_monkey/issues/61)).

## Platform & Python Support

- **Python versions:** Standard GIL-enabled CPython **3.12 through 3.14** for
  both `altium-monkey` and `altium-cruncher`. Free-threaded Python builds are
  not currently part of the support contract.
- **Binary wheel platforms (`wn-geometer==2026.12.9`):** Windows `amd64`,
  macOS `arm64`, and Linux `x86_64`/`aarch64` (`manylinux_2_35`) — required for
  3D STEP bounds, whole-board STEP/GLB assemblies, Draco compression, and `C0`
  circular-arc HLR outlines.
- **Validation coverage:** Windows is the primary oracle validation platform
  against desktop Altium Designer captures; Linux and macOS are covered by
  automated clean-wheel tests and cross-platform font/rendering checks.

## Compatibility & Reporting Issues

We strive to maintain compatibility for documented public APIs between releases
and document any breaking changes and migration steps in
[Release Notes](releases/index.md). No tool can guarantee perfect compatibility
with every historical Altium file — if you encounter a parsing, serialization,
rendering, or interoperability issue, please open an issue on
[GitHub](https://github.com/wavenumber-eng/altium_monkey/issues) with the
smallest representative file that reproduces it.
