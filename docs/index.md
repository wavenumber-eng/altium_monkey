# altium-monkey, altium-cruncher & Agent Monkey

This repository ships three tools for Altium Designer
automation:

- **`altium-monkey`** — Python library for reading, authoring, compiling, and
  rendering Altium Designer files directly from automation.
- **`altium-cruncher`** (`acr` / `x3`) — companion command-line application
  built on `altium-monkey` and distributed from the same repository as a
  separate PyPI wheel.
- **[Agent Monkey](https://wavenumber-eng.github.io/altium_monkey/agent-monkey/)**
  ([source](https://github.com/wavenumber-eng/altium_monkey/tree/main/extensions/agent-monkey))
  — live Altium Designer extension (`X2.exe`) exposing live MCP tools, an
  embedded Agent Terminal, and interactive WebView reports over loopback.

Build the Monkey-themed static HTML site locally at any time with
`uv run python tools/build_docs.py` (or `--serve`).

## 1. Getting Started & Core Patterns

- [Installation & Packages](install.md) — installing `altium-monkey` (library)
  and `altium-cruncher` (`acr` CLI) with `uv` or `pip` across Python 3.12–3.14
- [Core API Patterns](api_patterns/index.md) — three abstraction tiers
  (CLI commands vs. high-level workflows vs. low-level document access and
  mutation), `ObjectCollection` ownership rules, and units
- [Asset & Library Extraction](api_patterns/assets.md) — high-level
  `asset_inventory(...)`, single-asset extraction, focused embedded PCB assets,
  and library split/merge workflows
- [Text & Font Rendering](fonts.md) — PCB Stroke/TrueType/Barcode flattening
  plus Schematic Paint IR Skia/HarfBuzz/GDI+ text and bundled fallback fonts
- [Known Limitations & Release Boundaries](known_limitations.md) — format
  support matrix, API/variant/OutJob boundaries, headless Linux notes, and
  Python/platform coverage

## 2. Domain Guides

### PCB Domain

- [PcbDoc](pcbdoc.md) — board authoring, mutation, custom pads, unions,
  embedded board arrays, and serialization boundaries
- [PCB Layers & Layer Stacks](pcb_layer_stacks.md) — Altium's four layer ID
  schemes, `PcbLayer` vs. `PcbLayerRef`, `PcbLayerContext`, V8/V9 Board6 stack
  precedence, `.stackup`, `.stackupx`, and V7 authoring limits
- [PcbLib](pcblib.md) — PCB footprint libraries, pads, vias, 3D models, and
  footprint SVG rendering
- [Fab & FabView](fab.md) — unified PCB fabrication layer for Gerber X2/X1, NC
  drill, IPC-2581B, ODB++, PCB SVG, Pick & Place, PCB BOM, panels,
  opt-in semantic polygon repour, and custom `FabView` queries
- [DRC, Timing & Semantic Polygon Repour (Experimental)](drc_and_pour.md) — headless
  PCB DRC (`altium_monkey.drc`, `acr drc` / `x3 drc`), 3D Z-stack timing
  and via-stub analysis (`altium_monkey.timing`, `acr timing` / `x3 timing`), saved waivers and
  batch options, and opt-in semantic signal-layer polygon repour
  (`altium_monkey.pour`, `Fab.with_repour_polygons`, `--repour`)
- [Impedance Field Solver Deep Dive](impedance_solver.md) — 2D quasi-TEM
  finite-volume impedance and propagation-delay solver behind `x3 impedance`
  and `--velocity-source field-solver` (Shortley-Weller cut-cell walls,
  `MIC(0)`-PCG, complementary-energy lower bound, Djordjevic-Sarkar dispersion,
  roughness models, trace slicing, validation tables, and primary references)
- [3D Z-Stack Timing & Via-Stub Deep Dive](zstack_timing.md) — multi-ply
  dielectric aggregation, four-tier planar slowness resolution, mid-plane Z-axis
  via transit integration, `AOD-092` accounting, backdrill-aware quarter-wave
  stub resonance (`f_qtr`), 3-tier Dijkstra xSignal extraction, timing DRC, and
  primary references
- [Gerber & NC Drill](gerber.md) — Ucamco 2026.05 Gerber X2/X1, Excellon 2:4
  metric NC drill, board-edge rout, custom extensions, virtual layers, and
  `acr gerbz` / `fab.jsonc`
- [IPC-2581B](ipc2581.md) — single-file schema-valid `.cvg` fabrication &
  assembly packages (`<StackupGroup>`, `<Bom>`/`<Avl>`, `merge_net_ties`,
  `edge_cutouts`, virtual layers, and `acr ipc2581` / `fab.jsonc`)
- [ODB++](odbpp.md) — ODB++ packages in
  Python and `acr odbpp` / `fab.jsonc` (`inch`/`mm`, `tgz`/`zip`/`directory`,
  positive/negative planes, virtual layers, `STEP-REPEAT`, rigid-flex `zones`,
  and `AOD-077`–`AOD-090` fixes)
- [Virtual Fab Layers](virtual_layers.md) — board-derived cutouts, Pin 1
  markers, diode polarity glyphs, passive symbols (capacitors, inductors,
  resistors), 3D assembly outlines, fitted designators, pad designator labels,
  orthogonal visibility & `VirtualLayerOptions`, and mechanical-layer baking

### Schematic Domain

- [SchDoc](schdoc.md) — schematic documents, `ObjectCollection` queries, mil
  authoring, templates, embedded images, and symbol extraction
- [SchLib](schlib.md) — schematic symbol libraries, merging, splitting, and SVG
- [Schematic Rendering & Paint IR](sch_paint_ir.md) — Paint IR A0 display
  lists, SVG/PNG rendering, editor views, automatic junctions, and legacy GOTIR
  migration

### Projects, Design & Multi-Board

- [PrjPcb](prjpcb.md) — project containers, parameters, variants, document
  reachability, and OutJobs
- [AltiumDesign & Compiled Design](altium_design.md) — project compilation
  (`design.b0` vs. C0 `AltiumCompilation` / `AltiumCompiledView`), compiled
  schematic graphs, netlists, BOM, and PnP
- [Multi-Board Systems](multiboard.md) — experimental `.PrjMbd`, `.MbsDoc`,
  `.MbaDoc` physical assembly poses, cross-board system netlists, and
  `AltiumSystem` C0 compilation & scoped schematic graphics
- [IntLib](intlib.md) — integrated library extraction and transactional
  authoring

### Draftsman & Desktop Automation

- [Draftsman](draftsman.md) — experimental `.PCBDwf` document workflows
- [Launcher & OutJobs](launcher_outjob.md) — Windows `X2.EXE` automation,
  `.OutJob` authoring, `AltiumOutJobRunner`, and operational limitations

## 3. CLI (`altium-cruncher` / `acr`)

- [CLI Quick Start & Configuration](cli/index.md) — `acr`, `altium-cruncher`,
  `ad`, `fab.jsonc`, `vdoc.jsonc`, `pcb.svg.config`, `toon.config`,
  `pcb-layer-step.jsonc`, `board-3d.jsonc`, and `bom.config`
- [Fabrication & Outputs](cli/fab.md) — `acr drc` / `timing` (experimental), `fab`, `gerbz`,
  `ipc2581`, `odbpp`, `vdoc`, `bom`, `pnp`, `jlc`, `pcb-layer-step`, `step`, and
  `glb`
- [Rendering & Design Review](cli/rendering.md) — `acr pcb-svg`, `toon`,
  `sch-svg`, `sch-ir`, `svg`, and `design` (`dr`)
- [Monkey Change Orders (MCO)](cli/mco.md) — declarative JSONC CAD automation
  with typed operations (`acr mco run`, `init`, `list`)
- [Full Command Reference](cli/commands.md) — complete catalog of every
  `altium-cruncher` command across compilation, libraries, authoring, change
  orders, and desktop automation

## 4. Examples & Python API Reference

- [Examples Showcase](examples/index.md) — runnable Python recipes indexed from
  `examples/manifest.toml` with filterable cards and inline SVG previews in the
  HTML site
- **Python API Reference** — exact class signatures, methods, properties,
  enums, and docstrings auto-generated from the declared Python package surface
  (`tools/build_docs.py` -> `api/index.html`)

## 5. Output & Wire Contracts

- [Format Contracts](format_contracts/index.md) — stable output and wire
  guarantees for [Gerber](format_contracts/gerber.md),
  [SVG](format_contracts/svg.md), and
  [Schematic JSON Interop](format_contracts/schematic_interop.md)
- [JSON Schemas & TypeSpec](schemas/index.md) — unified TypeSpec rationale,
  wire vs. adapter boundary, revision scheme (`a0`/`b0`/`c0`), and published
  Draft 2020-12 JSON Schemas

## 6. Altium Output Differences (AOD)

- [Altium Output Differences](altium_output_differences.md) — standalone
  `AOD-nnn` register of every known difference between `altium-monkey`'s
  fabrication outputs and Altium Designer, plus options to reproduce Altium's
  form

## 7. Releases & Style

- [Release Notes](releases/index.md) (and latest summary in
  [RELEASE_NOTES.md](../RELEASE_NOTES.md)) — per-version changelog archive
- [Style Foundation](style.md) — Monkey Kit CSS theme, Altium Stroke webfonts,
  and HTML site build guide
