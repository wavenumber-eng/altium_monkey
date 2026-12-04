# Rust Cookbook

End-to-end recipes for working with Altium Designer files directly from Rust using
the `altium-monkey-*` workspace crates.

## 1. Read a `.PcbDoc` and Inspect Components & Board Origin

Use `PcbDocOwned::from_file` followed by `document::PcbDocument::from_pcbdoc_view`
for a typed, unit-safe read view of boards, pads, vias, tracks, regions, and components:

```rust
use std::path::Path;
use altium_monkey_pcb::PcbDocOwned;
use altium_monkey_pcb::document::PcbDocument;

pub fn summarize_board(path: &Path) -> Result<(), Box<dyn std::error::Error>> {
    let owned = PcbDocOwned::from_file(path)?;
    let view = owned.view()?;
    let doc = PcbDocument::from_pcbdoc_view(&view);

    let origin = doc.board_origin();
    println!(
        "Origin: ({:.2}, {:.2}) mils | Components: {} | Pads: {} | Vias: {}",
        origin.x().as_mils(),
        origin.y().as_mils(),
        doc.components().len(),
        doc.pads().len(),
        doc.vias().len(),
    );
    Ok(())
}
```

## 2. Inspect a `.SchDoc` and Parse a `.PrjPcb`

```rust
use std::path::Path;
use altium_monkey_design::{CompilerLimits, PrjPcb};
use altium_monkey_sch::SchDoc;

pub fn inspect_project(prj_path: &Path, sch_path: &Path) -> Result<(), Box<dyn std::error::Error>> {
    let prj_bytes = std::fs::read(prj_path)?;
    let prj = PrjPcb::from_bytes(&prj_bytes, CompilerLimits::default())?;
    println!("PCB document refs: {}", prj.pcbdoc_refs()?.len());

    let sch = SchDoc::open(sch_path)?;
    println!(
        "Schematic records: {} header + {} additional",
        sch.file_header_records().len(),
        sch.additional_records().len(),
    );
    Ok(())
}
```

## 3. Generate Gerber X2, NC Drill, IPC-2581B, ODB++ (v8.1u4), SVG, PnP & BOM

`altium_monkey_fab::Fab` normalizes a board once into a shared `FabView` and lowers
it consistently across every fabrication and assembly format:

```rust
use std::path::Path;
use altium_monkey_contracts::generated::fab_view::{
    FabOdbppArchive, FabOdbppPlaneMode, FabOdbppUnits,
};
use altium_monkey_fab::{
    BomOptions, Fab, FabContext, GerberOptions, Ipc2581Options, NcDrillOptions,
    OdbppOptions, PnpOptions, SvgOptions,
};
use altium_monkey_pcb::PcbDocOwned;

pub fn write_fab_outputs(pcb_path: &Path, out_dir: &Path) -> Result<(), Box<dyn std::error::Error>> {
    let owned = PcbDocOwned::from_file(pcb_path)?;
    let fab = Fab::new(&owned, &FabContext::default())?;

    // Gerber X2 + Excellon NC drill
    fab.to_gerbers(&GerberOptions::default())?
        .write(out_dir.join("gerbers"))?;
    fab.to_nc_drill(&NcDrillOptions::default())?
        .write(out_dir.join("drill"))?;

    // IPC-2581B (.cvg) package
    fab.to_ipc2581(&Ipc2581Options::default())?
        .write(out_dir.join("ipc2581"))?;

    // ODB++Design v8.1u4 package (default: inch, tgz, positive planes)
    fab.to_odbpp(&OdbppOptions::default())?
        .write(out_dir.join("odbpp"))?;

    // Metric ODB++ .zip with negative internal planes
    let odb_mm = OdbppOptions::default()
        .with_units(FabOdbppUnits::Mm)
        .with_archive(FabOdbppArchive::Zip)
        .with_plane_mode(FabOdbppPlaneMode::Negative);
    fab.to_odbpp(&odb_mm)?.write(out_dir.join("odbpp_mm"))?;

    // Composite PCB SVG, Pick & Place, and PCB BOM
    fab.to_svg(&SvgOptions::default())?
        .write(out_dir.join("svg"))?;
    fab.to_pnp(&PnpOptions::default())?
        .write(out_dir.join("pnp"))?;
    fab.to_bom(&BomOptions::default())?
        .write(out_dir.join("bom"))?;
    Ok(())
}
```

## 4. ODB++ & Gerber with Virtual Fab Layers + Mechanical Baking

Emit virtual layers (`CUTOUTS`, `PIN1_TOP`, `DIODES_TOP`, `ASSEMBLY_*`, `PAD_LABELS_*`)
into ODB++ or Gerber using shared `VirtualLayerOptions`, or bake them onto native
`.PcbDoc` mechanical layers:

```rust
use std::path::Path;
use altium_monkey_fab::virtual_layers::{
    BakeVirtualLayersOptions, CutoutLayerOptions, CutoutScope, Pin1LayerOptions, Pin1Style,
    VirtualDnpMode, VirtualLayerOptions, bake_virtual_layers_to_pcbdoc,
};
use altium_monkey_fab::{Fab, FabContext, OdbppOptions};
use altium_monkey_pcb::PcbDocOwned;

pub fn emit_and_bake_virtual_layers(
    pcb_path: &Path,
    out_dir: &Path,
) -> Result<(), Box<dyn std::error::Error>> {
    let mut owned = PcbDocOwned::from_file(pcb_path)?;

    // 1. Emit ODB++ with customized virtual layers
    let mut vopts = VirtualLayerOptions::default();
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

    let fab = Fab::new(&owned, &FabContext::default())?;
    let odb_opts = OdbppOptions::default().with_virtual_layers(vec![
        "CUTOUTS".into(),
        "PIN1_TOP".into(),
        "DIODES_TOP".into(),
        "ASSEMBLY_OUTLINES_TOP".into(),
        "ASSEMBLY_DESIGNATORS_TOP".into(),
        "PAD_LABELS_TOP".into(),
    ]);
    fab.to_odbpp_with_virtual(&odb_opts, Some(&vopts))?
        .write(out_dir.join("odbpp_virtual"))?;

    // 2. Bake virtual layers onto mechanical layers with User Union ownership
    let report = bake_virtual_layers_to_pcbdoc(&mut owned, &BakeVirtualLayersOptions::default())?;
    owned.save(out_dir.join("board_with_virtual_layers.PcbDoc"))?;
    println!(
        "Baked {} primitives across {} layers",
        report.total_added(),
        report.layers.len(),
    );
    Ok(())
}
```

## 5. Export Pure-Rust Analytic Micro-STEP & Compute STEP Bounds

`Fab::to_micro_step` builds an analytic B-Rep STEP AP242 (or AP214) alignment model
with zero OpenCASCADE runtime dependency, and `step_bounds` computes rotated 3D STEP
model bounds in mils:

```rust
use std::path::Path;
use altium_monkey_fab::micro_step::{DrillMode, FabMicroStepOptions, OutlineMode, StepSchema};
use altium_monkey_fab::{Fab, FabContext};
use altium_monkey_pcb::PcbDocOwned;
use altium_monkey_pcb::step_bounds::{StepBoundsOptions, compute_step_file_bounds_mils};

pub fn export_step_and_check_bounds(
    pcb_path: &Path,
    step_out: &Path,
) -> Result<(), Box<dyn std::error::Error>> {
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
        "Wrote {} ({} solids, {} prototypes, {} instances)",
        step_out.display(),
        result.stats.solid_count,
        result.stats.prototype_count,
        result.stats.instance_count,
    );

    let bounds = compute_step_file_bounds_mils(
        step_out,
        &StepBoundsOptions {
            rotation_x_degrees: 90.0,
            rotation_z_degrees: 180.0,
            location_mils: [100.0, 200.0],
            z_offset_mils: 5.0,
            ..StepBoundsOptions::default()
        },
    )?;
    println!(
        "XY mils: {:?} | Standoff: {:.2} mil | Height: {:.2} mil",
        bounds.bounds_mils, bounds.min_z_mils, bounds.overall_height_mils,
    );
    Ok(())
}
```

## 6. Inspect & Reposition Parts in a Multi-Board Assembly (`.MbaDoc`, Experimental)

`altium_monkey_multiboard` loads `.PrjMbd`/`.MbsDoc` projects and lazily opens the
associated `.MbaDoc` physical assembly via `open_assembly()`. `mbadoc::Transform`
validates row-vector transforms in assembly millimeters, and `with_poses` / `save`
copy untouched ZIP entries raw:

```rust
use std::path::Path;
use altium_monkey_multiboard::mbadoc::{MbaError, Transform};
use altium_monkey_multiboard::project::MultiboardProject;

pub fn shift_board_pose(prj_path: &Path, out_path: &Path) -> Result<(), MbaError> {
    let project = MultiboardProject::from_file(prj_path)?;
    let Some(assembly) = project.open_assembly()? else {
        return Ok(());
    };
    let part = assembly.parts_by_designator("M2")[0];
    let uid = part.source_uid.as_deref().expect("part source UID");
    let shifted = part.transform.expect("transform").translated_mm(5.0, 0.0, 0.0)?;
    let rot = Transform::from_axis_angle_deg([0.0, 0.0, 1.0], 90.0, shifted.translation_mm())?;

    assembly.with_poses([(uid, rot)])?.save(out_path)
}
```

## 7. Diagnostics & Deterministic Output Patterns

For CI artifacts and reproducible snapshots, pin `FabContext::with_moment` and
`OdbppOptions::with_creation_date`, inspect `Fab::diagnostics()` and
`FabOutput::diagnostics()`, and prefer `FabOutput::write` when overwriting existing
files should be an error:

```rust
use std::path::Path;
use altium_monkey_contracts::generated::fab_view::FabSeverity;
use altium_monkey_fab::{Fab, FabContext, FabOutputStatus, OdbppOptions};
use altium_monkey_pcb::PcbDocOwned;

pub fn deterministic_odbpp(pcb_path: &Path, out_dir: &Path) -> Result<(), Box<dyn std::error::Error>> {
    let owned = PcbDocOwned::from_file(pcb_path)?;
    let ctx = FabContext::default().with_moment("2026-01-01T00:00:00Z");
    let fab = Fab::new(&owned, &ctx)?;

    for diag in fab.diagnostics() {
        eprintln!("[project {:?}] {}", diag.severity, diag.message);
    }

    let opts = OdbppOptions::default()
        .with_job_name("sensor_node")
        .with_creation_date("20260101.000000");
    let output = fab.to_odbpp(&opts)?;

    let error_count = output
        .diagnostics()
        .iter()
        .filter(|d| d.severity == FabSeverity::Error)
        .count();
    if output.status() == FabOutputStatus::Partial || error_count > 0 {
        for diag in output.diagnostics() {
            eprintln!("[odbpp {:?}] {}", diag.severity, diag.message);
        }
    }

    // write() fails if destination already exists; use write_over() to replace.
    output.write_over(out_dir)?;
    Ok(())
}
```

## Related

- [Portal Home](index.md) — crate architecture map and local `rustdoc` setup
- [Crates Reference](crates.md) — crate responsibilities, safety policy, and Cargo usage
- [Fabrication & Manufacturing](fab.md) — full `Fab`, ODB++, and `VirtualLayerOptions` reference
- [Multi-Board Systems](multiboard.md) — `.PrjMbd`, `.MbsDoc`, `AltiumSystem`, and `.MbaDoc` guide
