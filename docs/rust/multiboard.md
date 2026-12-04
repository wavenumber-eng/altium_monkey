# Multi-Board Systems (`altium-monkey-multiboard`)

> [!IMPORTANT]
> **Experimental Surface:** Multi-Board Systems (`.PrjMbd`, `.MbsDoc`, and `.MbaDoc`)
> remain **experimental**. Type names, fields, and diagnostics may evolve before
> stabilization.

`altium-monkey-multiboard` parses Altium multi-board projects (`.PrjMbd`), logical
system design documents (`.MbsDoc`), cross-board system netlists, unified C0
compiled systems (`AltiumSystem`), and physical 3D assemblies (`.MbaDoc`) with
validated row-vector transform math and targeted part-pose writing.

## Module Map

| Module | Key Types | Responsibility |
| --- | --- | --- |
| `prjmbd` | `PrjMbd`, `PrjMbdMember`, `PrjMbdMemberKind`, `PrjMbdPathForm` | Lenient `.PrjMbd` INI manifest reader, contiguous `Document1..N` visibility, path checks |
| `mbsdoc` | `MbsDoc`, `ObjectRef`, `RefKey`, `Module`, `Connection`, `PinPair` | Lenient `.MbsDoc` ZIP/JSON logical graph reader (format versions 1 and 2) |
| `project` | `MultiboardProject`, `ModuleResolution`, `ResolutionStatus`, `ResolutionRule` | Project facade, deterministic module-to-child resolution, opt-in `open_assembly()`, `assembly_part_for_module()` |
| `netlist` | `SystemNetlist`, `SystemNet`, `Link`, `Terminal`, `NetAlias`, `SYSTEM_NETLIST_SCHEMA` | Per-link Altium nets, exact child-pin joins, cross-board connected components, v1 JSON DTO |
| `system` | `AltiumSystem`, `AltiumSystemEndpoint`, `AltiumSystemFieldImpact`, `AltiumSystemSourceField` | Unified C0 system compilation compiling each unique child `.PrjPcb` once |
| `mbadoc` | `MbaDoc`, `Part`, `PartType`, `Transform`, `IntoPose`, `Settings`, `EngineFamily`, `Mate`, `TreeNode`, `ComponentPlacement`, `MbaError` | Physical `.MbaDoc` reader, lazy component/STEP access, validated row-vector mm transforms, targeted pose writes |
| `diagnostics` | `Diagnostic`, `DiagnosticCode`, `DiagnosticSeverity`, `Diagnostics` | Structured lenient diagnostics across 51 catalog codes |

## 1. Inspect `.PrjMbd` Membership, Resolve Modules & Build a System Netlist

`MultiboardProject::from_file` loads the `.PrjMbd` manifest and its `.MbsDoc`
logical system design without compiling child boards. Calling `resolve_modules`
performs deterministic lexical matching; calling `system_netlist` compiles each
resolved child `.PrjPcb` once and joins pins by exact unique ID:

```rust
use std::path::Path;
use altium_monkey_multiboard::{MultiboardProject, ResolutionStatus};

pub fn inspect_multiboard(prj_path: &Path) -> Result<(), std::io::Error> {
    let project = MultiboardProject::from_file(prj_path)?;

    for res in project.resolve_modules(None) {
        let target = res
            .member
            .as_ref()
            .map(|m| m.normalized_path.as_str())
            .unwrap_or("<unresolved>");
        println!(
            "{} -> {} ({:?} / {:?})",
            res.module_ref, target, res.status, res.rule
        );
        if res.status != ResolutionStatus::Resolved {
            for diag in &res.diagnostics {
                eprintln!("  [{:?}] {}", diag.severity, diag.message);
            }
        }
    }

    let netlist = project.system_netlist();
    println!(
        "Connectivity complete: {} | Links: {} | System nets: {}",
        netlist.connectivity_complete,
        netlist.links.len(),
        netlist.nets.len(),
    );
    Ok(())
}
```

Always check `netlist.connectivity_complete` before running automated cross-board
net checks or refactoring workflows.

## 2. Unified C0 System Compilation (`AltiumSystem`)

`AltiumSystem::from_file` (or `AltiumSystem::new_with_progress`) composes all
resolved child boards into the same C0 structural graph and compiled view used by
single-board `altium-monkey-design`:

```rust
use std::path::Path;
use altium_monkey_multiboard::{AltiumSystem, MultiboardProject, SystemError, SystemPreparationProgress};

pub fn compile_system(prj_path: &Path) -> Result<(), SystemError> {
    let project = MultiboardProject::from_file(prj_path)?;
    let system = AltiumSystem::new_with_progress(project, |ev| match ev {
        SystemPreparationProgress::PreparingBoard(path) => {
            println!("Preparing child board: {}", path.display());
        }
        SystemPreparationProgress::PreparedBoard { path, elapsed, succeeded } => {
            println!("Prepared {} in {:?} (ok={succeeded})", path.display(), elapsed);
        }
        SystemPreparationProgress::ResolvingConnections => println!("Resolving system links..."),
        SystemPreparationProgress::BuildingGraph => println!("Building C0 structural graph..."),
    })?;

    println!(
        "System endpoints: {} | Declared system docs: {}",
        system.endpoints().len(),
        system.declared_system_documents().len(),
    );
    let _graph = system.structural_graph();
    let _view = system.compiled_view();
    Ok(())
}
```

When multiple module occurrences share the same child `.PrjPcb`, `AltiumSystem`
compiles that child project once and retains its `AltiumPreparedDesign` snapshot
for subsequent graph queries and per-occurrence source tracing.

## 3. Physical Assemblies (`.MbaDoc`) & Targeted Pose Writing

`MbaDoc` reads `.MbaDoc` ZIP archives lazily (either standalone via `MbaDoc::from_file`
or opt-in from a project via `MultiboardProject::open_assembly()`, which cross-checks
`.PrjMbd` `DocumentUniqueId` against `docdata.json`).

### Coordinate & Transform Convention (`mbadoc::Transform`)

- `Transform` represents an immutable **row-vector 4×4 matrix** in **assembly millimeters**
  (`f32`), so points transform as `p_assembly = p_part * transform` with translation
  stored in `M41..M43` (indices `12, 13, 14`).
- High-level constructors (`from_row_major_mm`, `from_translation_mm`,
  `from_rotation_translation_mm`, `from_euler_xyz_deg`, `from_axis_angle_deg`)
  enforce finite, right-handed affine/rigid invariants (`M14..M34 = 0`, `M44 = 1`,
  `det > 0`) and normalize `-0.0` to `+0.0`.
- `from_raw_matrix` provides an explicit escape hatch for arbitrary finite 4×4 matrices.
- `MbaDoc::with_poses` keys updates by exact occurrence `source_uid`, splices only
  the top-level `Transform` JSON object, regenerates derived matrix properties cleanly,
  and copies untouched ZIP entries (`.stp`, `.c3d`, `geometry.bin`, root configs) raw
  without re-compressing.

### Reposition PCB & STEP Parts in `.MbaDoc`

```rust
use std::path::Path;
use altium_monkey_multiboard::mbadoc::{MbaError, PartType, Transform};
use altium_monkey_multiboard::project::MultiboardProject;

pub fn reposition_assembly_parts(prj_path: &Path, out_path: &Path) -> Result<(), MbaError> {
    let project = MultiboardProject::from_file(prj_path)?;
    let Some(assembly) = project.open_assembly()? else {
        return Ok(());
    };

    // Inspect engine metadata, parts, lock flags, and mates
    if let Some(settings) = assembly.settings() {
        println!(
            "Engine: {:?} (v{:?}.{:?})",
            settings.engine_family, settings.version, settings.subversion
        );
    }
    for part in assembly.parts() {
        let mates = part
            .source_uid
            .as_deref()
            .map(|uid| assembly.mates_for_part(uid).len())
            .unwrap_or(0);
        println!(
            "{:?} ({:?}) locked={} mates={}",
            part.designator, part.part_type, part.is_locked, mates
        );
    }

    // Shift board M2 by +5 mm along assembly X
    let m2 = assembly.parts_by_designator("M2")[0];
    let m2_uid = m2.source_uid.as_deref().expect("M2 source UID");
    let shifted_m2 = m2.transform.expect("M2 transform").translated_mm(5.0, 0.0, 0.0)?;

    // Rotate a standalone STEP hardware part 90 deg about Z
    let hardware = assembly
        .parts()
        .iter()
        .find(|p| p.part_type == PartType::Step)
        .expect("STEP part");
    let hw_uid = hardware.source_uid.as_deref().expect("STEP source UID");
    let rotated_hw = Transform::from_axis_angle_deg([0.0, 0.0, 1.0], 90.0, [12.0, -7.0, 9.0])?;

    // Atomic save preserving untouched STEP and geometry ZIP members raw
    assembly
        .with_poses([(m2_uid, shifted_m2), (hw_uid, rotated_hw)])?
        .save(out_path)
}
```

### Lazy Component Placements & Embedded STEP Extraction

Component placements and archived STEP payloads are decoded on demand so pose-only
reads stay fast on large assemblies:

```rust
use std::path::Path;
use altium_monkey_multiboard::mbadoc::{MbaDoc, MbaError};

pub fn extract_assembly_steps(mba_path: &Path) -> Result<(), MbaError> {
    let assembly = MbaDoc::from_file(mba_path)?;
    for part in assembly.parts() {
        let Some(uid) = part.source_uid.as_deref() else {
            continue;
        };
        let placements = assembly.part_components(uid)?;
        let step_members = assembly.list_step_models(uid)?;
        println!(
            "Part {:?}: {} component placements, {} STEP models",
            part.designator,
            placements.len(),
            step_members.len(),
        );
        for member in &step_members {
            let bytes = assembly.read_step_model_bytes(uid, member)?;
            println!("  {member}: {} bytes", bytes.len());
        }
    }
    Ok(())
}
```

> [!NOTE]
> `with_poses` allows moving parts with `is_locked == true` and preserves all
> `mates.matesjson` entries verbatim without running a mechanical constraint solver.
> Check `part.is_locked` and `assembly.mates_for_part(uid)` beforehand if your
> workflow should skip locked or constrained parts.

## Scope Boundaries

- **Logical files (`.PrjMbd`, `.MbsDoc`):** Read-only inspection, module resolution,
  netlist construction, and C0 system compilation.
- **Physical assemblies (`.MbaDoc`):** Metadata, mates, lazy component placements,
  raw STEP extraction, transform math, and targeted part-pose updates. Decoding
  `geometry.bin`/`.c3d` meshes, inserting/removing parts, and solving mechanical
  mates are out of scope.

## Related

- [Crates Reference](crates.md) — `altium-monkey-multiboard` and `altium-monkey-design` overview
- [Rust Cookbook](cookbook.md) — quick copy-paste recipes across PCB, Schematic, Fab, and Multi-Board
- [Fabrication & Manufacturing](fab.md) — child board fabrication exports from `altium-monkey-fab`
