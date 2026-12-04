# Workspace Crates Reference

The `altium-monkey` Rust workspace uses **Rust edition 2024** (`rust-version = "1.95"`)
and organizes Altium file I/O, contracts, rendering, compilation, multi-board systems,
and fabrication into independent crates.

> [!NOTE]
> All workspace crates currently declare `publish = false` while prebuilt
> `altium-cruncher` CLI binaries lead distribution. Consuming the crates directly
> uses Cargo workspace or path dependencies until crates.io publication opens.

## Dependency Layering

Higher-level crates compose lower-level crates without circular dependencies:

```text
  altium-monkey-core       (OLE/CFB, .IntLib, framing, units, budgets)
  altium-monkey-contracts  (TypeSpec-generated DTOs & option structs)
  altium-monkey-winfonts   (isolated Windows GDI font enumeration; no-op elsewhere)
         │
         ▼
  altium-monkey-text       (stroke fonts, TrueType shaping, 1D/2D barcodes)
         │
         ├──▶ altium-monkey-sch ──▶ altium-monkey-schematic (Paint IR -> SVG/PNG)
         │         │
         │         └──▶ altium-monkey-design (.PrjPcb, Design C0 / b0, BOM)
         │                   │
         │                   └──▶ altium-monkey-multiboard (.PrjMbd/.MbsDoc/.MbaDoc)
         │
         └──▶ altium-monkey-pcb (.PcbDoc, .PcbLib, PcbDocBuilder, STEP bounds)
                   │
                   └──▶ altium-monkey-fab (Fab/FabView -> Gerber/Drill/IPC-2581/ODB++/SVG/STEP)
                             │
                             └──▶ altium-cruncher (native standalone CLI)
```

## Crate-by-Crate Overview

### `altium-monkey-core`

Low-level Altium container and framing primitives shared by every domain crate:

- **OLE/CFB I/O (`ole`, `ole_writer`):** Read and write Altium compound documents
  with deterministic stream framing and size budgets.
- **Integrated Libraries (`intlib`):** Read `.IntLib` containers and inspect
  embedded schematic/PCB library payloads.
- **Records, Units & Budgets (`record`, `coord`, `text`, `resource_budget`):**
  Altium pipe-delimited parameter parsing, exact internal-unit coordinate helpers,
  CP-1252 decoding, and `SharedResourceBudget` guards against unbounded inputs.

### `altium-monkey-contracts`

Generated Rust structs, enums, builders, and JSON validators produced directly
from the workspace TypeSpec catalogs:

- `generated::fab_view`: `FabContextOptions`, `FabGerberOptions`, `FabNcDrillOptions`,
  `FabIpc2581Options`, `FabOdbppOptions` (plus `FabOdbppUnits`, `FabOdbppArchive`,
  `FabOdbppPlaneMode`), `FabSvgOptions`, `FabPnpOptions`, `FabBomOptions`,
  `FabViewRequestOptions`, `FabDiagnostic`, and `FabLayerItems`.
- `generated::sch_paint_ir`: Typed schematic Paint IR A0 command lists and diagnostics.
- `generated::sch_compiled_design`: Compiled schematic graph (`DesignB0`, `CompiledSchematicGraph`,
  `SchematicBomA0Component`) and C0 serialization models.

Every generated options struct derives `Default`, `Clone`, `Debug`, `PartialEq`,
`Serialize`, `Deserialize`, and fluent `.with_*` builder methods.

### `altium-monkey-text`

Self-contained text layout, font resolution, and barcode geometry:

- **Built-in vector stroke fonts (`stroke_text`, `pcb_text`):** Renders Altium
  `Default`, `SansSerif`, and `Serif` stroke fonts directly from native glyph tables
  with zero installed OS fonts required.
- **TrueType shaping & outlines (`truetype_text`, `embedded_face`, `font_resolver`):**
  Uses `harfrust` and `ttf-parser` to shape text, extract embedded `EmbeddedFonts6`
  streams, and fall back to bundled OFL Croscore stand-ins on Linux and macOS.
- **Barcodes (`barcode_encoders`, `barcode_qr`, `barcode_datamatrix`, `barcode_render`):**
  Generates Code 39, Code 128, QR, and DataMatrix vector geometry for PCB and
  fabrication layers.

### `altium-monkey-winfonts`

The workspace's single quarantined FFI boundary:

- On Windows, enumerates installed TrueType faces (`installed_truetype_faces`),
  OpenType CFF faces (`family_cff_faces`), and shell font directories (`font_folders`)
  via documented GDI and Shell calls.
- On Linux and macOS, compiles cleanly as an empty safe stub with no unsafe code.

### `altium-monkey-sch`

Binary and ASCII `.SchDoc` / `.SchLib` parsing, validation, and authoring:

- Opens schematic sheets (`SchDoc::open`) and symbol libraries (`SchLib`), exposing
  header and additional records, font tables, pins, harnesses, and IEEE symbol contours.
- Plans authored connectivity (`SchAuthoredConnectivityPlan`) and standalone bus
  definitions (`SchStandaloneBusPlan`) for downstream compilation and rendering.

### `altium-monkey-pcb`

Structural `.PcbDoc` and `.PcbLib` reading, authoring, and 3D model bounds:

- **`PcbDocOwned` / `PcbLibOwned`:** Memory-owned board and footprint library
  containers supporting deterministic `save(...)` round-trips.
- **`document::PcbDocument`:** Typed, unit-safe read view over board origin, stackup,
  components, pads, vias, tracks, arcs, fills, polygons, regions, texts, and nets.
- **`PcbDocBuilder` / `PcbLibBuilder`:** Handle-based board and footprint builders
  for programmatic authoring, embedded board panels, rules, and layer stacks.
- **`step_bounds`:** Computes rotated 3D STEP model bounding boxes in mils using
  Altium's `Rz * Ry * Rx` convention.

### `altium-monkey-schematic`

Schematic Paint IR A0 lowering and rendering:

- Lowers schematic sheets and library symbols into deterministic Paint IR scenes
  with native draw ordering, sheet zones, parameters, and junction coloring.
- Renders scenes to vector SVG and raster RGBA8 PNG (`resvg` + `tiny-skia`).

### `altium-monkey-design`

Project parsing and schematic design compilation:

- **`PrjPcb`:** Parses `.PrjPcb` manifests, document references, variants, and
  project parameters with explicit `CompilerLimits`.
- **`CompiledDesign`, `AltiumCompilation`, `AltiumCompiledView`, `AltiumStructuralGraph`:**
  Compiles hierarchical sheets, physical designators, net bridges, and BOM payloads
  with deterministic UUIDv7/canonical identity generation.

### `altium-monkey-multiboard`

Experimental multi-board systems stack (see the [Multi-Board Guide](multiboard.md)):

- **`prjmbd::PrjMbd` & `mbsdoc::MbsDoc`:** Lenient `.PrjMbd` INI and `.MbsDoc`
  ZIP/JSON readers with 51 typed `DiagnosticCode` variants.
- **`project::MultiboardProject` & `netlist::SystemNetlist`:** Deterministic
  module-to-child resolution, cross-board connected-component netlists, and v1 JSON.
- **`AltiumSystem`:** Compiles each unique child `.PrjPcb` once into a unified C0
  system graph with cross-board source-field impact tracing.
- **`mbadoc::MbaDoc` & `mbadoc::Transform`:** Reads `.MbaDoc` physical assemblies,
  mates, lazy component placements, and raw STEP payloads, and writes targeted
  part-pose updates while copying untouched ZIP members raw.

### `altium-monkey-fab`

Unified PCB fabrication pipeline built around a single normalized `FabView`
(see the [Fabrication Guide](fab.md)):

- Emits Gerber X2/X1 (`to_gerbers`), Excellon NC drill (`to_nc_drill`), IPC-2581B
  (`to_ipc2581`), ODB++Design v8.1u4 (`to_odbpp`), PCB SVG (`to_svg`, `to_layer_svgs`),
  Pick & Place (`to_pnp`), PCB BOM (`to_bom`), and analytic Micro-STEP (`to_micro_step`).
- Computes 17 board-derived virtual fab layers (`virtual_layers`) across Gerber,
  IPC-2581B, ODB++, SVG, and mechanical-layer baking (`bake_virtual_layers_to_pcbdoc`).

### `altium-cruncher`

Standalone native CLI composed exclusively from the public `altium-monkey-*`
crate APIs:

- Ships as prebuilt native executables (`altium-cruncher` / `x3` / `x3.exe`).
- Exposes `commands::run` and `commands::COMMANDS` so downstream Rust binaries can
  embed CLI subcommands directly.

## Workspace Policies

### `unsafe_code = "forbid"`

The workspace `Cargo.toml` sets:

```toml
[workspace.lints.rust]
unsafe_code = "forbid"
```

Every library crate and CLI binary inherits this lint. Only the Windows-specific
`ffi` module inside `altium-monkey-winfonts` carries a scoped, documented override
for GDI font enumeration.

### Deterministic Outputs

All writers avoid nondeterministic hash-map iteration, wall-clock timestamps (unless
explicitly provided via `FabContext::with_moment` or `creation_date`), and floating-point
formatting drift:

- Coordinates and tool sizes convert from exact integer nanometres.
- Generated archives (`.tgz` POSIX `ustar` and `.zip` DEFLATE) sort members
  lexicographically and apply fixed metadata timestamps.
- ODB++ inner ASCII files match the Python library byte-for-byte from the same `FabView`.

## Cargo Path & Workspace Usage

In a sibling Cargo workspace or application crate, declare path dependencies to the
exact `altium-monkey-*` crates you need:

```toml
[package]
name = "board-pipeline"
version = "0.1.0"
edition = "2024"

[dependencies]
altium-monkey-contracts = { path = "../altium_monkey/src/rs/altium-monkey-contracts" }
altium-monkey-core = { path = "../altium_monkey/src/rs/altium-monkey-core" }
altium-monkey-pcb = { path = "../altium_monkey/src/rs/altium-monkey-pcb" }
altium-monkey-fab = { path = "../altium_monkey/src/rs/altium-monkey-fab" }
altium-monkey-multiboard = { path = "../altium_monkey/src/rs/altium-monkey-multiboard" }
```

## Related

- [Portal Home](index.md) — status banner, crate architecture, and local `rustdoc` setup
- [Fabrication & Manufacturing](fab.md) — `Fab` API, ODB++ v8.1u4, and `VirtualLayerOptions`
- [Multi-Board Systems](multiboard.md) — `.PrjMbd`, `.MbsDoc`, and `.MbaDoc` APIs
- [Rust Cookbook](cookbook.md) — complete runnable snippets
