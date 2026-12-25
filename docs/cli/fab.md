# CLI: Fabrication & Manufacturing Outputs

These `acr` commands lower `.PcbDoc`, `.PrjPcb`, and `.PcbLib` designs through
the shared [`FabView`](../fab.md) pipeline to generate manufacturing packages,
baked mechanical documentation layers, assembly tables, fixture alignment models,
and populated boards for mechanical CAD or the web.

## Commands At A Glance

| Command | Purpose | Primary Inputs |
| --- | --- | --- |
| [`acr drc`](commands/drc.md) *(experimental)* | Run headless 15-rule PCB Design Rule Check (first release; supports `--rules`, `--via-mode`, `--repour`, `--batch-options`, `--show-waived`, `--json`, `--no-fail`) | `.PrjPcb` or `.PcbDoc` *(or omit for CWD auto-detect)* |
| [`acr timing`](commands/timing.md) *(experimental)* | Run 3D Z-stack xSignal timing, via-stub resonance analysis, and optional `--back-annotate-vias` (`Vias6` delay write-back) | `.PrjPcb` or `.PcbDoc` *(or omit for CWD auto-detect)* |
| [`x3 impedance`](commands/impedance.md) *(native `x3`)* | Run the built-in 2D quasi-TEM impedance field solver for board-profile audits, stackup line solving/synthesis, along-trace cross-section slicing (`--net`, `--diff-pair`, `--point`), routed-trace parasitic capacitance, and wideband frequency sweeps | `.PcbDoc` or `--stackup FILE` (`impedance.stackup.a0`) |
| [`acr fab`](commands/fab.md) | Write configured Gerber X2/X1, NC drill, optional IPC-2581B, and optional ODB++ from `fab.jsonc` (plus opt-in `bake_to_pcbdoc` and experimental `--repour`) | `.PrjPcb` or `.PcbDoc` *(or omit for CWD auto-detect)* |
| [`acr gerbz`](commands/gerbz.md) | Write Gerber and NC drill files only using `fab.jsonc` | `.PrjPcb` or `.PcbDoc` *(or omit for CWD auto-detect)* |
| [`acr ipc2581`](commands/ipc2581.md) | Write IPC-2581B (`.cvg`) fabrication packages only using `fab.jsonc` | `.PrjPcb` or `.PcbDoc` *(or omit for CWD auto-detect)* |
| [`acr odbpp`](commands/odbpp.md) | Write ODB++ packages (`.tgz`, `.zip`, or directory tree) directly into `<output>` | `.PrjPcb` or `.PcbDoc` *(or omit for CWD auto-detect)* |
| [`acr vdoc`](commands/vdoc.md) (`virtual-doc`, `virtual_doc`) | Bake `FabView` virtual layers onto Altium mechanical layers (`MECHANICAL35..51` defaults) using `vdoc.jsonc` | `.PrjPcb`, `.PcbDoc`, or `.PcbLib` |
| [`acr bom`](commands/bom.md) | Generate normalized schematic or project BOMs (`CSV`, `JSON`, `XLSX`) using `bom.config` | `.PrjPcb` or `.SchDoc` |
| [`acr pnp`](commands/pnp.md) | Export Pick and Place placement tables (`CSV`, `JSON`, `XLSX`, `CPL`) using `bom.config` | `.PrjPcb` |
| [`acr jlc`](commands/jlc.md) | Generate JLCPCB BOM + CPL XLSX bundle with colorized missing-JLCPCB-Part-# table | `.PrjPcb` |
| [`acr pcb-layer-step`](commands/pcb-layer-step.md) | Generate analytic, instanced 3D layer alignment STEP models via the pure-Python Micro-STEP AP242/AP214 engine | `.PcbDoc` or `.PrjPcb` |
| [`acr step`](commands/step.md) | Write the board stack and placed 3D bodies as a STEP assembly | `.PrjPcb` or `.PcbDoc`, or run in the project folder |
| [`acr glb`](commands/glb.md) | Write a textured board and its parts as one GLB for the web | `.PrjPcb` or `.PcbDoc`, or run in the project folder |

## `acr fab`, `acr gerbz`, `acr ipc2581`, And `acr odbpp`

All four commands share one hierarchical `fab.jsonc` schema (`fab_config.a0`),
auto-discover sibling `.PrjPcb` files for project special strings and variants,
and reuse a persistent 3D HLR cache when virtual assembly layers are enabled.

```powershell
# Generate a starter fab.jsonc with documented defaults
acr fab --init-config --config fab.jsonc

# Run all enabled outputs (Gerber + NC drill + optional IPC-2581B + optional ODB++)
acr fab project.PrjPcb --config fab.jsonc -o out/fab

# Force ODB++ on for one `acr fab` run (writes to out/fab/odbpp/)
acr fab project.PrjPcb --odbpp -o out/fab

# Run Gerber + NC drill only (ignoring outputs.ipc2581 and outputs.odbpp)
acr gerbz board.PcbDoc -o out/gerbers

# Run IPC-2581B only (ignoring gerber/drill/odbpp)
acr ipc2581 board.PcbDoc -o out/ipc2581

# Run standalone ODB++ export (Python `acr` or native `x3`)
acr odbpp board.PcbDoc -o out/odbpp
acr odbpp board.PcbDoc -o out/odbpp --units mm --plane-mode negative --archive zip --json
```

Key capabilities configured through `fab.jsonc`:

- **Selective Gerber film toggles**: toggle `keepout`, `profile`,
  `pad_masters`, `drill_guide`, `drill_drawing`, `virtual_layers.cutouts.on_profile`,
  and `mechanical_layers` (`[]`, `["used"]`, `["altium"]`, or explicit selectors).
- **Dual-key custom extensions**: remap any Gerber output extension using
  either `FabView` layer keys (`"PROFILE"`, `"KEEPOUT"`, `"MECHANICAL8"`,
  `"CUTOUTS"`, `"PAD_LABELS_TOP"`) or Altium default extensions (`"GTL"`,
  `"GTO"`, `"GM"`, `"GPLT"`).
- **All 17 board-derived virtual layers & unified `"virtual_layers"` config**:
  configure `cutouts`, `pin1` (including `exclude_two_pin_prefixes: ["X", "Y"]`
  so 2-pin crystals stay clean while 4-pin oscillators and explicit `PIN1_PAD`
  stay marked), `diodes`, `capacitors`, `inductors`, `resistors`,
  `assembly_outlines`, `assembly_designators`, and **`pad_labels`** (`.GPLT` /
  `.GPLB` with `knockout`, `font_mode`, `skip_mechanical_pads`, and
  `include_through_hole`). Every component-scoped family supports
  `visibility_mode` (`"all" | "explicit"`, or `"all" | "polarized_only" | "explicit"`
  for `capacitors` and `inductors`) and its own Altium boolean parameter
  (`ASSEMBLY_OUTLINE`, `ASSEMBLY_DESIGNATOR`, `PIN1_MARKER`, `PAD_LABELS`,
  `DIODE_SYMBOL`, `CAPACITOR_SYMBOL`, `INDUCTOR_SYMBOL`, `RESISTOR_SYMBOL`)
  under one uniform `config > parameter > exclusions > visibility_mode`
  precedence (with DNP always winning). The exact same `"virtual_layers"`
  sub-struct is shared by `fab.jsonc`, `vdoc.jsonc`, `pcb.svg.config`,
  `acr toon`, `acr dr`, and MCO baking — with sibling `fab.jsonc` inherited
  read-only. Emits directly into Gerber X2 (`OtherDrawing`), IPC-2581B
  (`DOCUMENT`/`ASSEMBLY` layers outside `<StackupGroup>`), and ODB++ (`CONTEXT=MISC`, `TYPE=DOCUMENT` layers outside the physical `BOARD`
  stackup). See [Virtual Fab Layers](../virtual_layers.md).
- **Opt-in `bake_to_pcbdoc` section**: optionally bake configured virtual
  layers onto `.PcbDoc` mechanical layers as part of `acr fab` (`enabled: false`
  by default; supports `backup`, `clear_existing`, `set_layer_names`,
  `set_layer_pairs`, `designator_mode`, and `layers`).
- **IPC-2581B options**: configure `merge_net_ties`, `edge_cutouts`,
  `document_layers`, `include_virtual_layers`, `virtual_layers`, `bom`, and
  `populate`. See [IPC-2581B](../ipc2581.md).
- **ODB++ options**: enable `outputs.odbpp: true` (or pass
  `--odbpp` / `--no-odbpp`) and configure `odbpp.units` (`"inch"` or `"mm"`),
  `odbpp.archive` (`"tgz"`, `"zip"`, or `"directory"`), `odbpp.plane_mode`
  (`"positive"` or `"negative"`), `odbpp.job_name`, `odbpp.creation_date`,
  `odbpp.document_layers`, `odbpp.include_virtual_layers`, and
  `odbpp.virtual_layers` (or `--virtual-layers` / `--no-virtual-layers` on
  `acr odbpp`). See [ODB++](../odbpp.md).
- **Experimental semantic polygon repour (`--repour`)**: pass `--repour` to
  `acr fab`, `acr gerbz`, `acr ipc2581`, `acr odbpp`, or `acr drc` to recompute
  active signal-layer polygon pours from semantic design rules instead of using
  cached `.PcbDoc` pour copper (first release; cached copper remains the
  default). See [PCB DRC & Semantic Polygon Repour](../drc_and_pour.md).
- **Fonts & diagnostics**: configure TrueType font policy (`altium` or
  `embedded_first`, `files`, `folders`, `standard_only`) and inspect per-board
  reports (`<board>.fab-report.json`).

## `acr vdoc` And `vdoc.jsonc`

`acr vdoc` (aliases `virtual-doc`, `virtual_doc`) computes `FabView` virtual
layers and bakes them directly onto Altium mechanical layers of a `.PcbDoc`,
`.PrjPcb` (all listed boards), or `.PcbLib` through the MCO engine
(`pcbdoc.bake_virtual_layers` / `pcblib.bake_virtual_layers`).

Key behaviors & safety guards:

- **Safe high mechanical defaults (`MECHANICAL35..51`)**: Keeps baked virtual
  layers completely above Altium Designer's standard `MECHANICAL1..32` footprint
  library layers (3D bodies, courtyards, assembly, dimensions) while staying
  inside the authored `MECHANICAL1..53` range.
- **Occupied-layer collision guard (`--force`)**: Before clearing or baking any
  target mechanical layer, `acr vdoc` runs `detect_mechanical_layer_collisions`.
  If any target layer holds 3D `component_bodies` or non-virtual primitives,
  `acr vdoc` prints a colorized collision table and **refuses to overwrite**
  until you remap the layer in `vdoc.jsonc` or pass `--force`.
- **First-run auto-creation & `fab.jsonc` inheritance**: If no `vdoc.jsonc`
  exists beside the input (and `--dry-run` is not set), `acr vdoc` writes a
  commented starter `vdoc.jsonc` automatically. Virtual-layer styling,
  visibility, and per-component overrides are inherited automatically from a
  sibling `fab.jsonc` whenever present, and can be selectively overridden inside
  `vdoc.jsonc`'s optional `"virtual_layers"` object.
- **Safe in-place `.bak` backup & `--dry-run`**: Overwriting in place creates
  `<input>.bak` by default (customize with `--backup-path`, skip with
  `--no-backup`, or write a separate file with `-o/--output`). Use `--dry-run`
  to preview layer counts without writing files.
- **Clean removal (`--clear` / `--clear-only`, `--keep-layers`)**: Pass
  `acr vdoc --clear` (alias `--clear-only`) to remove previously baked virtual
  primitives and virtual User Unions from the layers configured in `vdoc.jsonc`
  (or `--layers`/`--map`) without redrawing anything — and cleanly hide/unpair
  emptied virtual mechanical layers (`MECHENABLED=FALSE`, `USEDBYPRIMS=FALSE`,
  removed from `MECHPAIR*` and `LAYERSET*`, default `Mechanical N` name) so
  they disappear from Altium Designer's layer list. Pass `--keep-layers` with
  `--clear` to leave the layer names/pairs enabled. Enforces the exact same
  `.bak` backup, `--dry-run`, and occupied-layer collision guard (`--force`).

```powershell
# Generate a starter commented vdoc.jsonc template
acr vdoc --init-config --config vdoc.jsonc

# Preview baking on a project or board without writing files
acr vdoc project.PrjPcb --dry-run

# Bake in place (creates <board>.PcbDoc.bak first, blocks on occupied layers)
acr vdoc project.PrjPcb

# Write to a separate file and filter specific virtual layers
acr vdoc board.PcbDoc -o out/board_vdoc.PcbDoc --layers CUTOUTS,PIN1_TOP,PAD_LABELS_TOP

# Override layer mapping on the command line or force-clear an occupied layer
acr vdoc board.PcbDoc --map PAD_LABELS_TOP=MECHANICAL44 --force

# Remove previously baked virtual primitives, unions, and hide emptied layers
acr vdoc project.PrjPcb --clear --dry-run
acr vdoc project.PrjPcb --clear
acr vdoc project.PrjPcb --clear --keep-layers

# Bake outlines, Pin 1, and pad labels into a .PcbLib (all or selected footprints)
acr vdoc footprints.PcbLib --footprints QFN48,BGA64 -o out/footprints_vdoc.PcbLib
```

### Annotated `vdoc.jsonc` Example

```jsonc
{
  "schema": "vdoc_config.a0",

  // Virtual layers to bake into .PcbDoc boards (safe defaults: MECHANICAL35..51).
  "layers": {
    "CUTOUTS": "MECHANICAL35",
    "PIN1_TOP": "MECHANICAL36",
    "PIN1_BOTTOM": "MECHANICAL37",
    "DIODES_TOP": "MECHANICAL38",
    "DIODES_BOTTOM": "MECHANICAL39",
    "ASSEMBLY_OUTLINES_TOP": "MECHANICAL40",
    "ASSEMBLY_OUTLINES_BOTTOM": "MECHANICAL41",
    "ASSEMBLY_DESIGNATORS_TOP": "MECHANICAL42",
    "ASSEMBLY_DESIGNATORS_BOTTOM": "MECHANICAL43",
    // Optional layers (uncomment to bake):
    // "PAD_LABELS_TOP": "MECHANICAL44",
    // "PAD_LABELS_BOTTOM": "MECHANICAL45",
    // "CAPACITORS_TOP": "MECHANICAL46",
    // "CAPACITORS_BOTTOM": "MECHANICAL47",
    // "INDUCTORS_TOP": "MECHANICAL48",
    // "INDUCTORS_BOTTOM": "MECHANICAL49",
    // "RESISTORS_TOP": "MECHANICAL50",
    // "RESISTORS_BOTTOM": "MECHANICAL51"
  },

  // Virtual layers to bake when running `acr vdoc` on a .PcbLib.
  "pcblib_layers": {
    "ASSEMBLY_OUTLINES_TOP": "MECHANICAL40",
    "PIN1_TOP": "MECHANICAL36",
    "PAD_LABELS_TOP": "MECHANICAL44"
  },

  "backup": true,                           // Create <input>.bak before in-place save
  "clear_existing": true,                   // Idempotently wipe prior virtual primitives/unions
  "set_layer_names": true,                  // Name target layers (e.g. "Virtual Pin 1 Top")
  "set_layer_pairs": true,                  // Pair top/bottom virtual mechanical layers
  "designator_mode": "strokes",             // "strokes" (M1..M53) or "native_text" (M1..M16)
  "cutouts_union_name": "Virtual_Cutouts",  // User Union grouping board-level CUTOUTS
  "union_designators_with_component": true  // Group free designators with their component
}
```

## Whole-board STEP and GLB

In the folder with your `.PrjPcb`, run `acr step` / `x3 step` for mechanical CAD or `acr glb` / `x3 glb` for a browser. Cruncher reads the boards listed in the project and writes one file per board under `./output/step` or `./output/glb`. To export one board from a project, use `--doc` with its name or project-relative path. If two boards have the same filename, the output keeps their project folders so each has its own file. An explicit `.PcbDoc` opens the board directly.

`acr step` and `acr glb` run in pure Python using `wn-geometer` (no `x3` executable required). `x3 step` and `x3 glb` are the standalone native Rust equivalents distributed for Windows x64. Place the matching Geometer executable beside `x3.exe`, install `wn-geometer` in your Python environment, or set `GEOMETER_EXE` to its full path.

Both runtimes share Geometer `2026.12.9`'s CAD-neutral assembly and GLB engine: STEP exports write the board stack via `geometer.micro_step` / `geometer-micro-step` and invoke `geometer step-assembly` whenever component models, free board-level 3D bodies, or resolved embedded board array child instances are included (single-board bare exports with both `--no-component-models` and `--no-board-models` need no external process). GLB exports invoke `geometer glb-assembly` for native C++ 2D face-texture rasterization, optional geometry-mode extrusions, STEP tessellation, and optional Google Draco mesh compression. For embedded board array panels, each unique child `.PcbDoc` is built once and instanced per array placement (including rotated and mirrored copies); missing or cyclic child `.PcbDoc` files emit a warning and fall back to the flattened geometry stored in the panel `.PcbDoc`.

To keep settings with a project, save `board-3d.jsonc` beside its `.PrjPcb` (or run `acr step --write-config board-3d.jsonc`). For a standalone board, save it beside the `.PcbDoc`. Both commands read this file. You can also choose a file with `--config` or override any setting on the command line.

```jsonc
{
  // Keep the board logo and connectors, hide footprint ink and pours, and compress GLB.
  "designators": false,
  "footprint_graphics": false,
  "copper_polygons": false,
  "via_barrels": false,
  "mask_color": "#245DA5",
  "mask_opacity": 0.65,
  "compression": "draco",
  "surface_mode": "texture",
  "metadata": "component"
}
```

| Setting | What it changes |
| --- | --- |
| `outer_copper`, `inner_copper` | Include top/bottom copper and internal copper layers independently. `outer_copper` defaults to `true`; `inner_copper` defaults to **`false` in both STEP and GLB** (pass `--inner-copper` to include internal copper layers). Omitting copper preserves board thickness and component heights. |
| `component_copper`, `board_copper`, `copper_polygons` | Filter copper by ownership (component pads vs board-level tracks/vias/fills) and polygon pours independently. All default to `true`. |
| `via_barrels` | Emit plated cylindrical via barrels between drill spans. Defaults to `false` to keep STEP and GLB files lean. |
| `drills` | `"cut"` (default) subtracts drill holes from board slabs and layers; `"none"` skips cutting drills. |
| `silkscreen` | Includes ink on both faces by default. Set to `false` for a board without printed ink. |
| `designators`, `footprint_graphics`, `board_graphics` | Show printed reference labels, other footprint-owned marks, and free board-level silkscreen art independently. `designators` defaults to **`false` in STEP and `true` in GLB**; `footprint_graphics` and `board_graphics` default to `true`. |
| `component_models`, `board_models` | Include fitted part bodies and free board-level 3D bodies independently. Both default to `true`. |
| `exclude_component_models` | Array of case-insensitive designator or glob patterns to omit (e.g. `["J1", "SH*"]`; matches repeatable `--exclude-component-model`). Defaults to `[]`. |
| `mask_color`, `mask_opacity` | Override the board's mask appearance on both faces. Use `#RRGGBB` and a number from `0` (clear) to `1` (opaque). |
| `step_schema` | STEP application protocol: `"ap242"` (default) or `"ap214"`. Mask opacity is encoded in both schemas. |
| `compression` | GLB mesh compression: `"plain"` (default) or `"draco"` (`KHR_draco_mesh_compression`). The [GLB command page](commands/glb.md) shows the matching browser loader. |
| `surface_mode` | GLB surface artwork mode: `"texture"` (default, embedded PNG face maps) or `"geometry"` (extruded 3D triangles for outer copper, solder mask, and silkscreen). |
| `texture_pixels_per_mm`, `texture_ppi`, `texture_max_size` | GLB texture-mode resolution controls: `texture_pixels_per_mm` (`1..500`, default `40`), mutually exclusive `texture_ppi` (`25..12700`, where `1016 ppi = 40 ppm`), and `texture_max_size` (`16..8192`, default `4096`). |
| `metadata` | GLB glTF `extras` detail: `"component"` (default: `occurrence`, `kind`, `designator`, `side`, plus optional `footprint`, `comment`, `description`, `model_name`; board nodes carry `occurrence`, `kind: "board"`) or `"minimal"` (`occurrence` only). |
| `html_viewer` | GLB only (`--html` / `--no-html`, default `false`). Writes a minimal standalone single-file Three.js viewer (`<board>.html`) with the GLB embedded inline, orbit/arcball controls, scene tree, and metadata inspector. |

## `acr pcb-layer-step` And `pcb-layer-step.jsonc`

`acr pcb-layer-step` generates 3D CAD STEP alignment models (with per-body RGB
colors and a companion JSON manifest) for mechanical enclosure checks, test
fixtures, and mating-board alignment.

Powered by `altium-cruncher`'s pure-Python **Micro-STEP AP242/AP214** engine:

- **Exact analytic curves**: Circular pads, holes, annuli, rounded rectangles,
  obround capsules, and circular-arc tracks/outlines emit true analytic STEP
  `CIRCLE` / `CYLINDRICAL_SURFACE` entities rather than faceted polygon
  approximations.
- **Assembly instancing**: Repeated identical pad, via, and drill shapes share
  one geometric representation placed via STEP `NEXT_ASSEMBLY_USAGE_OCCURRENCE`
  transforms — keeping output STEP files compact and fast to open in CAD tools.
- **Fast 2D drill cutting & optional fusion**: Performs 2D planar drill
  subtraction and optional region unioning before 2.5D extrusion — eliminating
  heavy 3D B-rep boolean bottlenecks and OCCT timeouts on dense multi-thousand-pad
  boards.
- **Multi-output presets & test-point highlights**: One `pcb-layer-step.jsonc`
  file can emit multiple layer STEP files (e.g. `bottom`, `top`, `outline-only`)
  with distinct feature colors, Z thickness bias (preventing Z-fighting), and
  designator-matched highlight rules (`TP*`, `J*`, etc.).

```powershell
# Write a commented starter pcb-layer-step.jsonc template
acr pcb-layer-step --init-config --config pcb-layer-step.jsonc

# Export using sibling pcb-layer-step.jsonc (auto-creates template if absent)
acr pcb-layer-step board.PcbDoc -o out/step

# Override layer, drill mode, or emit board outline only
acr pcb-layer-step project.PrjPcb --doc board.PcbDoc --layer bottom --drill-hole-mode overlay
acr pcb-layer-step board.PcbDoc --outline-only -o out/outline
```

### Annotated `pcb-layer-step.jsonc` Example

```jsonc
{
  "schema": "altium_cruncher.pcb_layer_step.config.a0",
  "outputs": [
    {
      "name": "bottom",
      "layer": "bottom",
      "output_step": "{board}_{layer}.step",
      "thickness_mm": 0.035,
      "z_mm": 0.0,
      "include_board_outline": true,
      "board_outline": {
        "width_mm": 0.2,
        "color": "#FFFF00",
        "cutouts": true,
        "cutout_color": "#FFFF00"
      },
      "features": {
        "component_pads": {
          "mode": "matching_designators",
          "include_designators": ["TP*", "M*"],
          "color": "#B87333",
          "thickness_bias_mm": 0.01,
          "highlight_rules": [
            // Highlight test-point pads in red as a dedicated STEP body
            { "designators": ["TP*"], "color": "red", "step_body_name": "test_points" }
          ]
        },
        "tracks": { "enabled": false, "color": "#B87333" },
        "polygons": { "enabled": false, "color": "#7A8F2A", "thickness_bias_mm": 0.003 },
        "vias": { "enabled": false, "color": "#C08540", "thickness_bias_mm": 0.006 }
      },
      "drills": {
        "mode": "overlay",                 // "auto" | "cut" | "overlay" | "none"
        "selected_component_mode": "cut",  // 2D boolean hole cut on selected pads
        "other_component_mode": "none",
        "free_pad_mode": "overlay",
        "minimum_diameter_mm": 0.85,
        "shape": "ring",                   // "solid" | "ring"
        "ring_width_mm": 0.12,
        "plated_color": "#666666",
        "non_plated_color": "#00AEEF"
      },
      "fuse_copper": false
    }
  ]
}
```

## `acr bom`, `acr pnp`, `acr jlc`, And `bom.config`

`acr bom`, `acr pnp`, and `acr jlc` share one JSON/JSONC configuration schema
(`altium_cruncher.bom.config.a0`, auto-discovered from `./bom.config` or loaded
explicitly via `--config <path>` such as `--config bom-pnp.jsonc`).

Updated BOM & JLCPCB defaults:

- **Concise BOM output columns**: `bom.output_fields` defaults to
  `["quantity", "designators", "mfg", "mpn", "description"]` grouped by
  `["mfg", "mpn", "description"]`, outputting both `raw-json` and formatted
  `grouped-xlsx` workbooks.
- **DNP placement at end**: `bom.dnp_placement` defaults to `"end"` (with
  `split_dnp: true` and `highlight_dnp_rows: true`) so fitted production lines
  stay cleanly grouped at the top and Not-Fitted rows appear highlighted at the
  bottom.
- **`acr jlc` missing-JLCPCB-Part-# terminal check**: When generating JLCPCB
  BOM + CPL XLSX bundles, `acr jlc` checks every fitted grouped BOM line for a
  populated `jlcpcb_part_number` (matching `JLCPCB Part #`, `JLC Part #`,
  `LCSC Part #`, `LCSC`, etc.) and prints a **colorized missing-parts terminal
  table** (`QTY`, `DESIGNATORS`, `VALUE`, `FOOTPRINT`, `MPN`, `MFG`) plus a
  warning summary banner whenever any fitted line lacks an LCSC/JLCPCB part
  number.

```powershell
# Write a starter BOM/PnP JSONC config template (default ./bom.config or custom path)
acr bom --write-config bom-pnp.jsonc

# Export grouped BOM (variants, XLSX/CSV/JSON, DNP lines placed at end)
acr bom project.PrjPcb --config bom-pnp.jsonc -o out/bom

# Export Pick and Place placements (mm/mils, position modes, variants)
acr pnp project.PrjPcb --config bom-pnp.jsonc -o out/pnp

# Export JLCPCB BOM + CPL XLSX bundle and inspect any missing LCSC part numbers
acr jlc project.PrjPcb --config bom-pnp.jsonc -o out/jlc
```

Use `acr bom --help`, `acr pnp --help`, and `acr jlc --help` for variant
selection (`--variant`, `--all-variants`), `--position-mode`, `--exclude-no-bom`,
and output template options.

## Related Guides

- [Impedance Field Solver Deep Dive](../impedance_solver.md) — mathematical formulation, validation tables, and limits behind `x3 impedance` and `--velocity-source field-solver`
- [3D Z-Stack Timing & Via-Stub Deep Dive](../zstack_timing.md) — physical models, planar slowness resolution, mid-plane Z-axis via delay, quarter-wave stub resonance (`f_qtr`), and xSignal graph extraction behind `acr timing` / `x3 timing`
- [PCB DRC, 3D Z-Stack Timing & Semantic Polygon Repour](../drc_and_pour.md) — 15-rule DRC coverage, tapeout sign-off expectations, Z-stack timing, and `--repour`
- [Fab & FabView](../fab.md) — Python API behind `acr fab`, `gerbz`, `ipc2581`, and `odbpp`
- [Gerber & NC Drill](../gerber.md) — Gerber X2/X1, Excellon NC drill, custom extensions, and virtual layers
- [IPC-2581B](../ipc2581.md) — single-file `.cvg` fabrication & assembly export (`acr ipc2581`)
- [ODB++](../odbpp.md) — ODB++ units, archives, planes, virtual layers, and `AOD-077`–`AOD-090`
- [Virtual Fab Layers](../virtual_layers.md) — all 17 virtual layers, pad labels, and mechanical-layer baking API
- [Monkey Change Orders (MCO)](mco.md) — `pcbdoc.bake_virtual_layers`, `pcblib.bake_virtual_layers`, and `pcbdoc.export_layer_step`
- [Gerber Contract](../format_contracts/gerber.md) — Gerber X2/X1 specification guarantees
- [AOD Register](../altium_output_differences.md) — documented differences vs. Altium Designer
