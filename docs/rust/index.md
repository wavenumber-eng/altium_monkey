# altium-monkey.rs — Rust Workspace & Crates

> [!WARNING]
> **Pre-Release / Binaries-First Distribution:** Today, the primary native distribution
> is the prebuilt standalone `altium-cruncher` (`x3` / `x3.exe`) CLI binary. The Rust
> workspace crates (`altium-monkey-*`) are not yet published on crates.io — crate
> publication is prepared separately while this standalone `altium-monkey.rs` portal
> grows for Rust power users and native integrators.

`altium-monkey` is backed by a modular native Rust workspace implementing Altium
Designer file I/O (`.PcbDoc`, `.PcbLib`, `.SchDoc`, `.SchLib`, `.IntLib`, `.PrjPcb`),
schematic Paint IR rendering, design compilation, experimental multi-board systems
(`.PrjMbd`, `.MbsDoc`, `.MbaDoc`), pure-Rust fabrication outputs (Gerber X2/X1,
Excellon NC drill, IPC-2581B, ODB++Design v8.1u4, PCB SVG, Pick & Place, PCB BOM,
17 virtual fab layers, and analytic Micro-STEP AP242/AP214), and the native
`altium-cruncher` CLI.

## Quick Start

While the crates are consumed via local Cargo path dependencies in the workspace,
add only the slices you need in `Cargo.toml`:

```toml
[dependencies]
altium-monkey-contracts = { path = "../src/rs/altium-monkey-contracts" }
altium-monkey-pcb = { path = "../src/rs/altium-monkey-pcb" }
altium-monkey-fab = { path = "../src/rs/altium-monkey-fab" }
```

Load a `.PcbDoc` once, normalize it through `Fab`, and emit deterministic
Gerber X2 and ODB++Design v8.1u4 packages from the same shared draw:

```rust
use std::path::Path;
use altium_monkey_contracts::generated::fab_view::{
    FabOdbppArchive, FabOdbppPlaneMode, FabOdbppUnits,
};
use altium_monkey_fab::{Fab, FabContext, GerberOptions, OdbppOptions};
use altium_monkey_pcb::PcbDocOwned;

pub fn export_board(pcb_path: &Path, out_dir: &Path) -> Result<(), Box<dyn std::error::Error>> {
    let owned = PcbDocOwned::from_file(pcb_path)?;
    let fab = Fab::new(&owned, &FabContext::default())?;

    // Gerber X2 set
    fab.to_gerbers(&GerberOptions::default())?
        .write(out_dir.join("gerbers"))?;

    // ODB++Design v8.1u4 archive (metric .zip with negative internal planes)
    let odb_opts = OdbppOptions::default()
        .with_units(FabOdbppUnits::Mm)
        .with_archive(FabOdbppArchive::Zip)
        .with_plane_mode(FabOdbppPlaneMode::Negative);
    fab.to_odbpp(&odb_opts)?.write(out_dir.join("odbpp"))?;
    Ok(())
}
```

## Crate Architecture

Each workspace crate owns a focused dependency slice so downstream integrators only
compile the layers they use (for example, pure schematic or text consumers do not
pull in PCB or fabrication crates):

| Crate | Responsibility | Key Public Entry Points |
| --- | --- | --- |
| **`altium-monkey-core`** | OLE/CFB compound document reading/writing, parameter framing, `.IntLib` containers, unit helpers, and shared resource budgets | `ole::OleFile`, `intlib::AltiumIntLib`, `SharedResourceBudget` |
| **`altium-monkey-contracts`** | Typed boundary DTOs generated from TypeSpec schemas (Paint IR, compiled design, `FabView`, Gerber/NC drill/IPC-2581/ODB++/SVG options) | `generated::fab_view::*`, `generated::sch_paint_ir::*`, `generated::sch_compiled_design::*` |
| **`altium-monkey-text`** | Altium vector stroke font tables, embedded TrueType extraction, Croscore stand-ins, HarfBuzz-compatible shaping, and 1D/2D barcode encoders | `stroke_text`, `truetype_text`, `font_resolver`, `barcode_render` |
| **`altium-monkey-winfonts`** | Isolated Windows GDI font enumeration adapter (the **only** crate permitting `unsafe`; empty no-op on Linux/macOS) | `installed_truetype_faces`, `font_folders`, `GdiFace` |
| **`altium-monkey-sch`** | `.SchDoc` and `.SchLib` binary/ASCII reading, validation, IEEE contours, and authoring models | `SchDoc`, `SchLib`, `SchAuthoredConnectivityPlan` |
| **`altium-monkey-pcb`** | `.PcbDoc` and `.PcbLib` reading, typed `document::PcbDocument` view, handle-based `PcbDocBuilder`, and rotated STEP model bounds | `PcbDocOwned`, `PcbLibOwned`, `PcbDocBuilder`, `document::PcbDocument`, `step_bounds` |
| **`altium-monkey-schematic`** | Schematic Paint IR A0 lowering and SVG / raster PNG rendering via `resvg` + `tiny-skia` | Paint IR builder, SVG and PNG renderers |
| **`altium-monkey-design`** | `.PrjPcb` parsing, variant resolution, checked Design C0 / b0 graph compilation, and prepared schematic graphics | `PrjPcb`, `CompiledDesign`, `CompilerLimits`, `AltiumCompilation`, `AltiumCompiledView` |
| **`altium-monkey-multiboard`** | Experimental `.PrjMbd`, `.MbsDoc`, and `.MbaDoc` assembly parsing, targeted pose writing, cross-board netlists, and System C0 compilation | `prjmbd::PrjMbd`, `mbsdoc::MbsDoc`, `mbadoc::MbaDoc`, `mbadoc::Transform`, `MultiboardProject`, `AltiumSystem` |
| **`altium-monkey-fab`** | Unified `Fab` / `FabView` pipeline: Gerber X2/X1, NC drill, IPC-2581B, ODB++Design v8.1u4, PCB SVG, PnP/BOM, 17 virtual fab layers, mechanical-layer baking, and pure-Rust analytic Micro-STEP AP242/AP214 | `Fab`, `FabView`, `Fab::to_gerbers`, `Fab::to_nc_drill`, `Fab::to_ipc2581`, `Fab::to_odbpp`, `Fab::to_odbpp_with_virtual`, `Fab::to_svg`, `Fab::to_pnp`, `Fab::to_bom`, `Fab::to_micro_step`, `virtual_layers` |
| **`altium-cruncher`** | Standalone native Rust CLI (`x3` / `x3.exe`) with terminal formatting, strict `stderr` UI / `stdout` payload separation, and mountable command library | `commands::run`, `commands::COMMANDS` |

## Safety & Build Policy

- **Memory safety:** Every crate except the quarantined Windows font-lookup adapter
  (`altium-monkey-winfonts`) enforces `unsafe_code = "forbid"` at the Cargo workspace level.
- **Pure-Rust fabrication:** Gerber X2/X1, Excellon NC drill, IPC-2581B XML,
  ODB++Design v8.1u4, PCB SVG, virtual fab layers, and analytic Micro-STEP
  AP242/AP214 export run with zero OpenCASCADE or external native runtime dependencies.
- **Deterministic outputs:** Numeric fields convert from exact integer nanometres,
  archive entries are emitted in sorted order with fixed timestamps, and repeated runs
  with identical inputs produce identical digests.
- **Locked toolchain & provenance:** Native CLI builds pin the Rust toolchain via
  `rust-toolchain.toml` (Rust edition `2024`, MSRV `1.95`), build with `--locked`,
  embed commit provenance in `--build-info`, and bundle third-party crate license notices.

## Generating Local `rustdoc` API Reference

All workspace crates are checked under `RUSTDOCFLAGS="-D warnings"` and
`cargo test --workspace --doc`. To generate local `rustdoc` HTML styled with
Monkey Kit and mount it directly inside this standalone portal:

```powershell
# 1. Generate workspace rustdoc with Monkey Kit styling
$header = (Resolve-Path "tools/_docs_site/rustdoc-header.html").Path
$banner = (Resolve-Path "tools/_docs_site/rustdoc-before-content.html").Path
$env:RUSTDOCFLAGS = "--html-in-header $header --html-before-content $banner -D warnings"
cargo doc --workspace --no-deps

# 2. Build the standalone Rust docs portal with Crate API mounted at api/
python tools/build_rust_docs.py --rustdoc-dir target/doc
```

## Guides & References

- [Crates Reference](crates.md) — crate-by-crate breakdown, layering diagram, safety policy, and Cargo usage
- [Fabrication & Manufacturing (`altium-monkey-fab`)](fab.md) — `Fab`, Gerber, NC drill, IPC-2581B, ODB++ v8.1u4, SVG, PnP/BOM, Virtual Layers, and Micro-STEP
- [Multi-Board Systems (`altium-monkey-multiboard`)](multiboard.md) — `.PrjMbd`, `.MbsDoc`, cross-board netlists, C0 system compilation, and `.MbaDoc` pose editing
- [Rust Cookbook](cookbook.md) — end-to-end recipes for `.PcbDoc`, `.SchDoc`, `.PrjPcb`, Fab outputs, ODB++ & virtual layers, Multi-Board assemblies, and diagnostics
