# Fabrication & Manufacturing (`altium-monkey-fab`)

`altium-monkey-fab` turns a loaded `.PcbDoc` into every fabrication and assembly
deliverable from one shared normalized geometry draw (`FabView`):

- **Gerber X2 / X1** (`Fab::to_gerbers`, `Fab::to_gerbers_with_virtual`)
- **Excellon NC Drill & Rout** (`Fab::to_nc_drill`)
- **IPC-2581B (`.cvg`)** (`Fab::to_ipc2581`, `Fab::to_ipc2581_with_virtual`)
- **ODB++Design v8.1u4** (`Fab::to_odbpp`, `Fab::to_odbpp_with_virtual`)
- **PCB Composite & Per-Layer SVG** (`Fab::to_svg`, `Fab::to_layer_svgs`, and `*_with_virtual`)
- **Pick & Place CSV & PCB BOM CSV** (`Fab::to_pnp`, `Fab::to_bom`)
- **Pure-Rust Analytic Micro-STEP AP242/AP214** (`Fab::to_micro_step`)
- **17 Virtual Fab Layers & Mechanical-Layer Baking** (`virtual_layers::VirtualLayerOptions`, `virtual_layers::bake_virtual_layers_to_pcbdoc`)

## The `Fab` Pipeline & `FabOutput`

Create a [`Fab`](crates.md#altium-monkey-fab) once per board with `Fab::new(&owned, &context)`.
All `to_*` methods reuse the same internal board draw, never mutate disk until you call
`FabOutput::write` (fail if a target file exists) or `FabOutput::write_over` (replace
existing files), and collect non-fatal board findings in `FabOutput::diagnostics()`.

```rust
use std::path::Path;
use altium_monkey_fab::{
    BomOptions, Fab, FabContext, FabOutputStatus, GerberOptions, Ipc2581Options,
    NcDrillOptions, OdbppOptions, PnpOptions, SvgOptions,
};
use altium_monkey_pcb::PcbDocOwned;

pub fn build_fab_package(pcb_path: &Path, out_dir: &Path) -> Result<(), Box<dyn std::error::Error>> {
    let owned = PcbDocOwned::from_file(pcb_path)?;

    // Tier 1 context: optional project, variant, parameters, embedded-board
    // parameter policy (.with_embedded_board_project_parameters(...)), and moment
    let ctx = FabContext::default()
        .with_variant("A")
        .with_moment("2026-01-01T00:00:00Z");
    let fab = Fab::new(&owned, &ctx)?;

    // Emit every deliverable from one shared Fab draw
    let gerbers = fab.to_gerbers(&GerberOptions::default())?;
    let drill = fab.to_nc_drill(&NcDrillOptions::default())?;
    let ipc = fab.to_ipc2581(&Ipc2581Options::default())?;
    let odb = fab.to_odbpp(&OdbppOptions::default())?;
    let svg = fab.to_svg(&SvgOptions::default())?;
    let pnp = fab.to_pnp(&PnpOptions::default())?;
    let bom = fab.to_bom(&BomOptions::default())?;

    for (subdir, output) in [
        ("gerbers", &gerbers),
        ("drill", &drill),
        ("ipc2581", &ipc),
        ("odbpp", &odb),
        ("svg", &svg),
        ("pnp", &pnp),
        ("bom", &bom),
    ] {
        output.write(out_dir.join(subdir))?;
        if output.status() == FabOutputStatus::Partial {
            eprintln!(
                "Warning: {subdir} completed with {} diagnostics",
                output.diagnostics().len()
            );
        }
    }
    Ok(())
}
```

### One-Call Shortcuts (`PcbDocFabExt`)

If you only need a single output, import `PcbDocFabExt` to call `owned.to_odbpp(...)`,
`owned.to_gerbers(...)`, `owned.to_nc_drill(...)`, `owned.to_ipc2581(...)`,
`owned.to_svg(...)`, `owned.to_layer_svgs(...)`, `owned.to_pnp(...)`, or
`owned.to_bom(...)` directly on `PcbDocOwned`.

## Output Methods Reference

| Method | Options Type | Output Files | Key Capabilities |
| --- | --- | --- | --- |
| `Fab::to_gerbers` / `to_gerbers_with_virtual` | `GerberOptions` | `<stem>.GTL`, `.GBL`, `.GTO`, `.GTS`, `.GTP`, `.GM*`, `.GCU`, … | Gerber X2/X1, apertures, polarity, profile cutouts, optional virtual layers |
| `Fab::to_nc_drill` | `NcDrillOptions` | `<stem>-RoundHoles.TXT`, `-SlotHoles.TXT`, `-BoardEdgeRout.TXT`, … | Plated/non-plated round, slot, square, counterhole, and board-edge rout |
| `Fab::to_ipc2581` / `to_ipc2581_with_virtual` | `Ipc2581Options` | `<stem>.cvg` | Schema-valid IPC-2581B XML with stackup, BOM/AVL, StepRepeat panels, virtual layers |
| `Fab::to_odbpp` / `to_odbpp_with_virtual` | `OdbppOptions` | `<job>.tgz`, `<job>.zip`, or `<job>/...` | ODB++Design v8.1u4 (`inch`/`mm`, `tgz`/`zip`/`directory`, `positive`/`negative` planes, virtual layers) |
| `Fab::to_svg` / `to_svg_with_virtual` | `SvgOptions` | `board.svg` | Composite board render with configurable layer order, colors, clipping, and annotations |
| `Fab::to_layer_svgs` / `to_layer_svgs_with_virtual` | `SvgOptions` | `<KEY>.svg`, `DRILLS.svg` | Per-layer SVGs sharing one aligned frame for clean visual overlay |
| `Fab::to_pnp` | `PnpOptions` | `Pick Place for <stem>.csv` | Variant-aware component centroid table in imperial or metric units |
| `Fab::to_bom` | `BomOptions` | `Bill of Materials-<stem>.csv` | Grouped PCB BOM with configurable grouping keys, templates, and panel settings |
| `Fab::to_micro_step` | `micro_step::FabMicroStepOptions` | In-memory STEP AP242 / AP214 text | Pure-Rust analytic B-Rep alignment STEP with automatic pad/via instancing |

## ODB++Design v8.1u4 (`Fab::to_odbpp` & `OdbppOptions`)

`Fab::to_odbpp` lowers the board's `FabView` (`Geometry::Plotted`, `Copies::Steps`,
`VariantUse::Fabrication`, `FabEdgeCutouts::Fold`) into a complete Siemens
ODB++Design v8.1u4 job supporting 128+ copper layers, rigid-flex `zones`, backdrills,
microvias, counterholes, `STEP-REPEAT` panels, `eda/data`, `eda/shortf`, `cadnet`,
custom symbols, document layers, and all 17 virtual fab layers.

### `OdbppOptions` Builder API

`OdbppOptions` (type alias for `altium_monkey_contracts::generated::fab_view::FabOdbppOptions`)
exposes fluent builder methods for every option:

| Builder Method | Default | Values / Types | Meaning |
| --- | --- | --- | --- |
| `.with_units(...)` | `FabOdbppUnits::Inch` | `Inch`, `Mm` | Imperial (`UNITS=INCH`, 7 decimals = 2.54 nm) or metric (`UNITS=MM`, 6 decimals = 1 nm) using exact integer nanometre conversion |
| `.with_archive(...)` | `FabOdbppArchive::Tgz` | `Tgz`, `Zip`, `Directory` | Deterministic POSIX `ustar` `.tgz`, deterministic `.zip`, or validated unpacked directory tree |
| `.with_plane_mode(...)` | `FabOdbppPlaneMode::Positive` | `Positive`, `Negative` | Positive resolved split-plane copper (`POLARITY=POSITIVE`, `FID C`) or negative plane clearances (`POLARITY=NEGATIVE`, `FID L`) |
| `.with_job_name(...)` | Board file stem | `impl Into<String>` | Sanitized top-level archive root and `misc/info` `PRODUCT_MODEL_NAME` (`[a-z0-9_.+-]`, max 64 chars) |
| `.with_creation_date(...)` | Deterministic epoch | `impl Into<String>` | `YYYYMMDD.HHMMSS` or ISO 8601 timestamp for `CREATION_DATE` / `SAVE_DATE` |
| `.with_document_layers(...)` | All non-empty | `Vec<FabLayerKey>` | Explicit `DOCUMENT` layer keys (`KEEPOUT`, `MECHANICAL<n>`, `DRILLDRAWING<n>`), or empty `vec![]` for none |
| `.with_virtual_layers(...)` | `vec![]` | `Vec<FabLayerKey>` | Virtual layer keys emitted as `CONTEXT=MISC`, `TYPE=DOCUMENT` layers outside the physical `BOARD` stackup |

```rust
use std::path::Path;
use altium_monkey_contracts::generated::fab_view::{
    FabOdbppArchive, FabOdbppPlaneMode, FabOdbppUnits,
};
use altium_monkey_fab::{Fab, FabContext, OdbppOptions};
use altium_monkey_pcb::PcbDocOwned;

pub fn export_odbpp_variants(pcb_path: &Path, out_dir: &Path) -> Result<(), Box<dyn std::error::Error>> {
    let owned = PcbDocOwned::from_file(pcb_path)?;
    let fab = Fab::new(&owned, &FabContext::default())?;

    // 1. Default imperial .tgz with positive internal planes
    fab.to_odbpp(&OdbppOptions::default())?
        .write(out_dir.join("odbpp_default"))?;

    // 2. Metric .zip with negative internal planes and fixed timestamp
    let metric_zip = OdbppOptions::default()
        .with_units(FabOdbppUnits::Mm)
        .with_archive(FabOdbppArchive::Zip)
        .with_plane_mode(FabOdbppPlaneMode::Negative)
        .with_job_name("controller_rev2")
        .with_creation_date("20260101.000000");
    fab.to_odbpp(&metric_zip)?
        .write(out_dir.join("odbpp_metric_zip"))?;

    // 3. Unpacked directory tree with explicit document layers only
    let unpacked = OdbppOptions::default()
        .with_archive(FabOdbppArchive::Directory)
        .with_document_layers(vec!["KEEPOUT".into(), "MECHANICAL1".into()]);
    fab.to_odbpp(&unpacked)?
        .write(out_dir.join("odbpp_dir"))?;
    Ok(())
}
```

### Lowering Directly from a `FabView`

When your pipeline already holds a `FabView` configured for ODB++
(`Geometry::Plotted`, `Copies::Steps`, `VariantUse::Fabrication`,
`FabEdgeCutouts::Fold`), you can call `altium_monkey_fab::odbpp::write_odbpp`
or `write_odbpp_with_virtual` directly:

```rust
use altium_monkey_contracts::generated::fab_view::FabEdgeCutouts;
use altium_monkey_fab::odbpp::write_odbpp_with_virtual;
use altium_monkey_fab::{
    Copies, Fab, FabContext, Geometry, OdbppOptions, VariantUse, ViewOptions,
};
use altium_monkey_pcb::PcbDocOwned;

pub fn odbpp_from_view(owned: &PcbDocOwned) -> Result<Vec<u8>, Box<dyn std::error::Error>> {
    let fab = Fab::new(owned, &FabContext::default())?;
    let view_opts = ViewOptions::default()
        .with_geometry(Geometry::Plotted)
        .with_copies(Copies::Steps)
        .with_variant(VariantUse::Fabrication)
        .with_edge_cutouts(FabEdgeCutouts::Fold);
    let view = fab.view(&view_opts)?;
    let out = write_odbpp_with_virtual(&view, &OdbppOptions::default(), Some("board"), None)?;
    Ok(out.files()[0].data.clone())
}
```

From the command line, the standalone native `altium-cruncher odbpp` binary
exposes the exact same lowering engine, automatically creates a starter
`fab.jsonc` beside the input when absent (or on `--init-config`), and prints a
formatted console summary table and closing banner (or structured JSON with
`--json`).

## Virtual Fab Layers (`VirtualLayerOptions` & `to_odbpp_with_virtual`)

`altium_monkey_fab::virtual_layers` computes **17 board-derived virtual layers**
consistently across Gerber, IPC-2581B, ODB++, SVG, and `.PcbDoc` mechanical-layer baking:

| Category | Canonical Keys | Aliases |
| --- | --- | --- |
| **Cutouts** | `CUTOUTS` | — |
| **Pin 1 / Polarity** | `PIN1_TOP`, `PIN1_BOTTOM` | `POLARITY_TOP`, `POLARITY_BOTTOM`, `PIN_1_TOP`, `PIN_1_BOTTOM` |
| **Diodes** | `DIODES_TOP`, `DIODES_BOTTOM` | — |
| **Passives** | `CAPACITORS_TOP`, `CAPACITORS_BOTTOM`, `INDUCTORS_TOP`, `INDUCTORS_BOTTOM`, `RESISTORS_TOP`, `RESISTORS_BOTTOM` | — |
| **Assembly** | `ASSEMBLY_OUTLINES_TOP`, `ASSEMBLY_OUTLINES_BOTTOM`, `ASSEMBLY_DESIGNATORS_TOP`, `ASSEMBLY_DESIGNATORS_BOTTOM` | — |
| **Pad Labels** | `PAD_LABELS_TOP`, `PAD_LABELS_BOTTOM` | — |

In ODB++, every non-empty virtual layer is declared with `CONTEXT=MISC`, `TYPE=DOCUMENT`,
and `POLARITY=POSITIVE` under its lowercase canonical name (e.g. `cutouts`, `pin1_top`,
`diodes_top`), keeping virtual annotations strictly outside the physical `CONTEXT=BOARD`
stackup and excluded from `eda/data` electrical nets. Empty virtual layers are omitted
automatically.

### Configuring `VirtualLayerOptions`

```rust
use std::path::Path;
use altium_monkey_fab::virtual_layers::{
    CutoutLayerOptions, CutoutScope, Pin1LayerOptions, Pin1Style, VirtualDnpMode,
    VirtualFontMode, VirtualLayerOptions, VirtualStrokeFont,
};
use altium_monkey_fab::{Fab, FabContext, GerberOptions, OdbppOptions};
use altium_monkey_pcb::PcbDocOwned;

pub fn export_with_virtual_layers(
    pcb_path: &Path,
    out_dir: &Path,
) -> Result<(), Box<dyn std::error::Error>> {
    let owned = PcbDocOwned::from_file(pcb_path)?;
    let fab = Fab::new(&owned, &FabContext::default())?;

    let mut vopts = VirtualLayerOptions::default();
    vopts.font_mode = VirtualFontMode::Stroke;
    vopts.stroke_font = VirtualStrokeFont::SansSerif;
    vopts.dnp_mode = VirtualDnpMode::Omit;
    vopts.cutouts = CutoutLayerOptions {
        scope: CutoutScope::Interior,
        hatch: true,
        hatch_pitch_mm: 1.0,
        ..CutoutLayerOptions::default()
    };
    vopts.pin1 = Pin1LayerOptions {
        style: Pin1Style::Dot,
        diode_ak_labels: true,
        ..Pin1LayerOptions::default()
    };

    let requested: Vec<String> = vec![
        "CUTOUTS".into(),
        "PIN1_TOP".into(),
        "DIODES_TOP".into(),
        "ASSEMBLY_OUTLINES_TOP".into(),
        "ASSEMBLY_DESIGNATORS_TOP".into(),
        "PAD_LABELS_TOP".into(),
    ];

    // ODB++ with virtual layers
    let odb_opts = OdbppOptions::default().with_virtual_layers(requested.clone());
    fab.to_odbpp_with_virtual(&odb_opts, Some(&vopts))?
        .write(out_dir.join("odbpp"))?;

    // Gerber X2 with the exact same virtual layers and styling
    let gerber_opts = GerberOptions::default().with_virtual_layers(requested);
    fab.to_gerbers_with_virtual(&gerber_opts, Some(&vopts))?
        .write(out_dir.join("gerbers"))?;
    Ok(())
}
```

### Baking Virtual Layers into `.PcbDoc` Mechanical Layers

Use `bake_virtual_layers_to_pcbdoc` to stamp virtual layers onto native mechanical
layers with User Union ownership so re-baking can cleanly replace prior primitives:

```rust
use std::path::Path;
use altium_monkey_fab::virtual_layers::{
    BakeVirtualLayersOptions, bake_virtual_layers_to_pcbdoc,
};
use altium_monkey_pcb::PcbDocOwned;

pub fn bake_to_mechanical(pcb_path: &Path, out_path: &Path) -> Result<(), Box<dyn std::error::Error>> {
    let mut owned = PcbDocOwned::from_file(pcb_path)?;
    let report = bake_virtual_layers_to_pcbdoc(&mut owned, &BakeVirtualLayersOptions::default())?;
    owned.save(out_path)?;
    println!("Baked {} primitives across {} layers", report.total_added(), report.layers.len());
    Ok(())
}
```

## Pure-Rust Analytic Micro-STEP (`Fab::to_micro_step`)

`Fab::to_micro_step` builds an analytic B-Rep STEP AP242 or AP214 alignment model
directly from `FabView` using pure-Rust 2D booleans (`i_overlay`) and automatic
pad/via assembly instancing:

```rust
use std::path::Path;
use altium_monkey_fab::micro_step::{DrillMode, FabMicroStepOptions, OutlineMode, StepSchema};
use altium_monkey_fab::{Fab, FabContext};
use altium_monkey_pcb::PcbDocOwned;

pub fn export_micro_step(pcb_path: &Path, step_out: &Path) -> Result<(), Box<dyn std::error::Error>> {
    let owned = PcbDocOwned::from_file(pcb_path)?;
    let fab = Fab::new(&owned, &FabContext::default())?;

    let options = FabMicroStepOptions {
        layer_key: "BOTTOM".to_owned(),
        schema: StepSchema::Ap242,
        outline_mode: OutlineMode::Frame,
        drill_mode: DrillMode::Cut,
        highlight_test_points: true,
        ..FabMicroStepOptions::default()
    };
    let result = fab.to_micro_step(&options)?;
    std::fs::write(step_out, &result.step_text)?;
    println!(
        "Solids: {} | Prototypes: {} | Instances: {}",
        result.stats.solid_count,
        result.stats.prototype_count,
        result.stats.instance_count,
    );
    Ok(())
}
```

## Related

- [Crates Reference](crates.md) — `altium-monkey-fab` and `altium-monkey-contracts` architecture
- [Rust Cookbook](cookbook.md) — end-to-end recipes including diagnostics and deterministic patterns
- [Multi-Board Systems](multiboard.md) — `.PrjMbd` and `.MbaDoc` Rust workflows
