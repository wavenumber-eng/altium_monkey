# ODB++

`altium-monkey` and `altium-cruncher` (`acr`) write **ODB++** fabrication packages targeting the Siemens ODB++Design v8.1
Update 4 specification (`ODB_VERSION_MAJOR=8`, `ODB_VERSION_MINOR=1`)
directly from the shared [`FabView`](fab.md) pipeline.

Both the Python library (`Fab.to_odbpp`) and the standalone native
`x3` CLI read the exact same normalized `FabView`
(`geometry="plotted"`, `copies="steps"`, `variant="fabrication"`,
`edge_cutouts="fold"`) and produce **deterministic, byte-identical inner ASCII
files** from the same view.

## Quick Start

### Python API

```python
from altium_monkey import AltiumPcbDoc

board = AltiumPcbDoc.from_file("board.PcbDoc")

# Shared Fab context (reuses one FabView draw across Gerber, NC drill, IPC-2581, ODB++, SVG)
fab = board.fab(variant="A")
odb = fab.to_odbpp()  # defaults: units="inch", archive="tgz", plane_mode="positive"
odb.write("out/odbpp")  # writes out/odbpp/<job_name>.tgz

# One-call shortcut on AltiumPcbDoc (accepts Tier 1 context + Tier 2 ODB++ options together)
odb_mm = board.to_odbpp(
    variant="A",
    units="mm",
    archive="zip",
    plane_mode="negative",
    job_name="controller_rev2",
)
odb_mm.write("out/odbpp", overwrite=True)
```

For custom pipelines that already hold a `FabView` (including a view reloaded
from JSON via `FabView.from_json` / `FabView.from_file`), call `write_odbpp`
directly:

```python
from altium_monkey.fab.odbpp import write_odbpp
from altium_monkey.fab_view_contracts.generated import FabOdbppOptions

view = fab.view(
    geometry="plotted",
    copies="steps",
    variant="fabrication",
    edge_cutouts="fold",
)
odb = write_odbpp(view, FabOdbppOptions(units="inch", archive="tgz"))
odb.write("out/odbpp")
```

### CLI (`acr` / `altium-cruncher`) & `fab.jsonc`

Both the Python CLI (`acr`) and the standalone native `altium-cruncher` binary
(which shares the exact same `FabView` export engine) expose the standalone
`odbpp` subcommand and combined `fab` export:

```powershell
# Initialize a commented starter fab.jsonc without running an export
acr odbpp --init-config --config fab.jsonc

# Standalone ODB++ export (writes ./output/odbpp/<job_name>.tgz by default)
acr odbpp board.PcbDoc -o out/odbpp

# Standalone metric archive with negative planes and structured JSON summary
acr odbpp board.PcbDoc -o out/odbpp --units mm --plane-mode negative --archive zip --json

# Unpacked directory tree with explicit job name and deterministic timestamp
altium-cruncher odbpp board.PcbDoc -o out/odbpp --archive directory --job-name rev_c --creation-date 20260101.000000

# Include explicit virtual layers (or omit all virtual layers with --no-virtual-layers)
acr odbpp board.PcbDoc -o out/odbpp --virtual-layers CUTOUTS --virtual-layers PIN1_TOP --virtual-layers DIODES_TOP
acr odbpp board.PcbDoc -o out/odbpp --no-virtual-layers

# Control diagnostic output & persistent 3D HLR cache (used by virtual assembly outlines)
acr odbpp board.PcbDoc -o out/odbpp --examples 5 --cache-dir .cache/svg-models
acr odbpp board.PcbDoc -o out/odbpp --no-cache --no-color

# Combined fabrication package: Gerbers + NC drill + ODB++ (into out/fab/odbpp/)
acr fab project.PrjPcb --odbpp -o out/fab

# Experimental (first release): repour active signal-layer polygons before export
acr odbpp board.PcbDoc --repour -o out/odbpp

# Disable ODB++ for one run even when outputs.odbpp is true in fab.jsonc
acr fab project.PrjPcb --no-odbpp -o out/fab
```

Interactive console runs print a structured summary header, output table
(container format, units, plane mode, status, archive size, and wall time),
board statistics (copper layers, components, nets, features, active virtual and
document layers), grouped diagnostics (capped by `--examples`, default `3`),
and a closing banner with the output path; pass `--json` for machine-readable
output (`odbpp.cli.a0`) or `--no-color` to disable ANSI styling.

Configure ODB++ persistently in `fab.jsonc` (`fab_config.a0`). Just like
`acr fab`, `acr gerbz`, and `acr ipc2581`, both `acr odbpp` and
`altium-cruncher odbpp` automatically create a commented starter `fab.jsonc`
with defaults beside the input (or at `--config`) on first run when absent, or
you can create one explicitly with `acr odbpp --init-config`:

```jsonc
{
  "schema": "fab_config.a0",
  "outputs": {
    "gerbers": true,
    "nc_drill": true,
    "ipc2581": false,
    "odbpp": true
  },
  "odbpp": {
    "units": "inch",                // "inch" (default) or "mm"
    "archive": "tgz",               // "tgz" (default), "zip", or "directory"
    "plane_mode": "positive",       // "positive" (default) or "negative"
    // "job_name": "my_board",      // optional; defaults to sanitized board stem
    // "creation_date": "20260101.000000", // optional YYYYMMDD.HHMMSS or ISO 8601
    // "document_layers": ["KEEPOUT", "MECHANICAL1"], // omit/["all"] for all non-empty, [] for none
    "include_virtual_layers": true, // mirror enabled virtual_layers.* from fab.jsonc
    "virtual_layers": []            // non-empty list overrides include_virtual_layers
  }
}
```

When run through `acr fab`, ODB++ outputs are written under `<output>/odbpp/`
and recorded in `<board>.fab-report.json` alongside `gerbers/` and `ipc2581/`.
See [`acr odbpp`](cli/commands/odbpp.md) and [`acr fab`](cli/commands/fab.md)
for the complete flag reference.

## Options Reference (`OdbppOptions` / `FabOdbppOptions`)

| Option | Default | Values | Meaning |
| --- | --- | --- | --- |
| `units` | `"inch"` | `"inch"`, `"mm"` | ODB++ unit system (`UNITS=INCH` 7-decimal imperial default, or `UNITS=MM` 6-decimal metric; [AOD-080](altium_output_differences.md#aod-080)) |
| `archive` | `"tgz"` | `"tgz"`, `"zip"`, `"directory"` | Output container: deterministic POSIX `ustar` `.tgz` ([AOD-089](altium_output_differences.md#aod-089)), deterministic `.zip`, or validated unpacked directory tree |
| `plane_mode` | `"positive"` | `"positive"`, `"negative"` | Internal `POWER_GROUND` plane polarity: positive resolved copper surfaces (default) or `POLARITY=NEGATIVE` negative plane films with `FID L` |
| `job_name` | board stem | `str` (sanitized) | Sanitized top-level job directory name and `misc/info` `PRODUCT_MODEL_NAME` (compact lowercase ASCII `[a-z0-9_.+-]`, <= 64 chars) |
| `creation_date` | deterministic epoch | `YYYYMMDD.HHMMSS` or ISO 8601 | Timestamp written to `misc/info` `CREATION_DATE` and `SAVE_DATE`; falls back to `moment` if supplied on `Fab`, else `19700101.000000` |
| `document_layers` | all non-empty | `list[str]` / `[]` / omitted | Non-electrical document layers (`KEEPOUT`, `MECHANICAL<n>`, `DRILLDRAWING<n>`) written as ODB++ `DOCUMENT` layers |
| `virtual_layers` | `()` | sequence of keys | Additional [virtual fab layers](virtual_layers.md) (`CUTOUTS`, `PIN1_*`/`POLARITY_*`, `DIODES_*`, `CAPACITORS_*`, `INDUCTORS_*`, `RESISTORS_*`, `ASSEMBLY_OUTLINES_*`, `ASSEMBLY_DESIGNATORS_*`, `PAD_LABELS_*`) written as `CONTEXT=MISC`, `TYPE=DOCUMENT` layers outside the physical `BOARD` stackup |
| `virtual_options` | `None` | `VirtualLayerOptions` | Keyword-only styling, visibility, font, and DNP policy shared across Gerber, IPC-2581B, ODB++, and SVG |
| `unconnected_inner_lands` | `"draw"` | `"draw"` | Keeps unconnected inner-layer pad/via lands and all physical copper/dielectric layers ([AOD-086](altium_output_differences.md#aod-086)); `"omit"` is reserved and currently raises `ValueError` |

## Virtual Fab Layers (`virtual_layers` / `include_virtual_layers`)

ODB++ supports the exact same **17 board-derived virtual layers** as
[Gerber](gerber.md) and [IPC-2581B](ipc2581.md) — `CUTOUTS`,
`PIN1_TOP`/`PIN1_BOTTOM` (aliases `POLARITY_TOP`/`POLARITY_BOTTOM`),
`DIODES_TOP`/`DIODES_BOTTOM`, `CAPACITORS_TOP`/`CAPACITORS_BOTTOM`,
`INDUCTORS_TOP`/`INDUCTORS_BOTTOM`, `RESISTORS_TOP`/`RESISTORS_BOTTOM`,
`ASSEMBLY_OUTLINES_TOP`/`ASSEMBLY_OUTLINES_BOTTOM`,
`ASSEMBLY_DESIGNATORS_TOP`/`ASSEMBLY_DESIGNATORS_BOTTOM`, and
`PAD_LABELS_TOP`/`PAD_LABELS_BOTTOM`:

- **Clean stackup separation:** Every non-empty virtual layer is declared in
  `matrix/matrix` with `CONTEXT=MISC`, `TYPE=DOCUMENT`, `POLARITY=POSITIVE`
  using its standard lowercase name (e.g., `cutouts`, `pin1_top`,
  `diodes_top`, `assembly_outlines_top`, `assembly_designators_top`,
  `pad_labels_top`). Virtual layers stay strictly outside the physical
  `CONTEXT=BOARD` buildup and are excluded from `eda/data` electrical nets and
  `cadnet` test-point lists.
- **Empty layers omitted automatically:** Matching IPC-2581B, a requested
  virtual layer with zero features on the board (for example `CUTOUTS` on a
  cutout-free board, or `*_BOTTOM` on a single-sided board) is omitted cleanly
  from `matrix/matrix` and `steps/<step>/layers/`.
- **Panel support:** On `STEP-REPEAT` panel boards, requested virtual layers
  are written onto each child step and unified in `matrix/matrix`.
- **Shared `VirtualLayerOptions`:** All visibility rules, `dnp_mode`, stroke
  vs. TrueType fonts, diode/passive styles, and pure geometric `knockout=True`
  behave identically across Gerber, IPC-2581B, ODB++, and SVG.

### Python API

```python
from altium_monkey import AltiumPcbDoc
from altium_monkey.fab import CutoutLayerOptions, Pin1LayerOptions, VirtualLayerOptions

board = AltiumPcbDoc.from_file("board.PcbDoc")
fab = board.fab(variant="A")

opts = VirtualLayerOptions(
    dnp_mode="omit",
    cutouts=CutoutLayerOptions(scope="interior", hatch=True, hatch_pitch_mm=1.0),
    pin1=Pin1LayerOptions(style="dot", diode_ak_labels=True),
)

odb = fab.to_odbpp(
    virtual_layers=(
        "CUTOUTS",
        "PIN1_TOP",
        "DIODES_TOP",
        "ASSEMBLY_OUTLINES_TOP",
        "ASSEMBLY_DESIGNATORS_TOP",
        "PAD_LABELS_TOP",
    ),
    virtual_options=opts,
)
odb.write("out/odbpp")
```

### CLI Flags & `fab.jsonc`

- **`fab.jsonc`:** `odbpp.include_virtual_layers` defaults to `true` (mirroring
  every enabled `virtual_layers.*` section automatically, matching
  `ipc2581.include_virtual_layers`). Set a non-empty `odbpp.virtual_layers`
  array to override the list explicitly, or `odbpp.include_virtual_layers: false`
  to omit virtual layers from ODB++ while keeping them enabled for Gerber/SVG.
- **`acr odbpp` flags:** Pass `--virtual-layers <KEY>` (repeatable) to include
  an explicit virtual layer set for one run, or `--no-virtual-layers` to omit
  all virtual layers even when enabled in `fab.jsonc`.

See [Virtual Fab Layers](virtual_layers.md) for the full 17-layer catalog and
`VirtualLayerOptions` reference.

## Units: `inch` Default vs. Metric `mm`

### Why `units="inch"` Is The Default

ODB++ originates from Genesis 2000, and the vast majority of CAM shops, Valor
NPI installations, and Altium reference captures expect `UNITS=INCH`. Defaulting
to `units="inch"` avoids legacy metric-handling quirks in older CAM readers
while preserving full native precision: 7 decimal places of an inch equals
**2.54 nm** (one exact Altium internal unit).

### Metric `units="mm"` & Per-Field Unit Domains

Metric export (`units="mm"`) uses 6 decimal places of a millimetre (**1 nm**
exact grid) and fixes Altium's metric scaling bugs
([AOD-080](altium_output_differences.md#aod-080)). Rather than applying one
blanket scale factor, every numeric field is converted directly from exact
integer nanometres through its typed ODB++ unit domain using
exact integer round-half-to-even arithmetic (zero float drift, no scientific
notation, `-0` normalized to `0`):

| Unit Domain | `units="inch"` | `units="mm"` | Where Used |
| --- | --- | --- | --- |
| `INCH_MM` | inches (7 dec, 2.54 nm) | mm (6 dec, 1 nm) | Feature coordinates (`P`, `L`, `A`, `S`, `OB`/`OS`/`OC`), `stephdr` datum/bounds/repeats, `.layer_dielectric`, `.comp_height`, `.board_thickness`, `CMP`/`TOP`/`PKG` coordinates |
| `MIL_MICRON` | mils (4 dec) | micrometres (3 dec) | Standard symbol names (`r`, `donut_r`, `s`, `rect`, `oval`, `rectxr`, `oct`, `rectxc`), drill `tools` (`DRILL_SIZE`, `FINISH_SIZE`, `MIN_TOL`, `MAX_TOL`), `.backdrill_max_depth`, `.backdrill_max_stub_drill` |
| `OZ_MICRON` | oz/ft² (4 dec) | micrometres (3 dec) | `.copper_weight` (using Altium's `1 oz = 1.378 mil = 35.0012 µm` basis) |
| `MIL_MM` | mils (4 dec) | mm (6 dec) | Drill `tools` `THICKNESS` |
| Literal constant | `0.002` | `0.002` | `netlists/cadnet/netlist` SMD test-point radius per ODB++ spec |

## Archive Containers (`tgz`, `zip`, `directory`)

| Container | `FabOutput` Files | Format Details |
| --- | --- | --- |
| `archive="tgz"` *(default)* | `<job_name>.tgz` (1 file) | Deterministic POSIX `ustar` tar stream compressed with gzip (deflate level 4). Every member lives under `<job_name>/...` matching `misc/info` `PRODUCT_MODEL_NAME`, avoiding Windows `MAX_PATH` issues with unpacked trees ([AOD-089](altium_output_differences.md#aod-089)). Verified with system `tar -tzf`. |
| `archive="zip"` | `<job_name>.zip` (1 file) | Deterministic DEFLATE `.zip` archive (level 4, fixed ZIP timestamp, sorted paths) rooted at `<job_name>/...`. |
| `archive="directory"` | `<job_name>/matrix/matrix`, `<job_name>/misc/info`, … (N files) | Unpacked relative directory tree written directly under the target folder. Every relative path segment is validated against directory traversal, Windows reserved device names (`CON`, `NUL`, `AUX`, `PRN`, `COM1`–`9`, `LPT1`–`9`), and NTFS case-insensitive collisions. |

Entity names (job name, step names, layer names, custom symbol names) are
deterministically sanitized to compact lowercase ASCII (`[a-z0-9_.+-]`, max 64
characters) with collision-free disambiguation ([AOD-088](altium_output_differences.md#aod-088),
[AOD-089](altium_output_differences.md#aod-089)).

## Internal Plane Polarity (`positive` vs. `negative`)

### What Altium Exports

Altium Designer exports internal power/ground planes with `TYPE=POWER_GROUND`
and `POLARITY=NEGATIVE`. On a negative ODB++ plane layer, the copper sheet is
implied and drawn features represent **voids**: pad/via clearances (antipads),
split-plane boundary tracks, board-edge pullback tracks, thermal relief spoke
gaps (`thr`/`ths`), and inverted text. Downstream CAM tools must invert the
layer and resolve which enclosed split islands belong to which net — a common
source of polarity misreads on complex multi-net split planes.

### Default `plane_mode="positive"` vs. `plane_mode="negative"`

`altium-monkey` supports both representations from the same `FabView`:

- **`plane_mode="positive"` (default):** Declares `TYPE=POWER_GROUND` with
  `POLARITY=POSITIVE` — fully valid under the ODB++ specification — and writes the
  resolved positive split-plane copper surfaces directly from `FabView`'s
  `PLANE<n>COPPER` layer, with every antipad, split gap, pullback, and thermal
  relief already cut cleanly into simple non-self-crossing `S` surfaces and
  `FID C` copper feature references in `eda/data`. Every CAM viewer reads the
  copper unambiguously without needing negative-plane inversion heuristics.
- **`plane_mode="negative"`:** Declares `TYPE=POWER_GROUND` with
  `POLARITY=NEGATIVE`, writes the board profile base surface followed by the
  negative plane clearance/void features from `PLANE<n>`, and links plane
  features in `eda/data` via `FID L` (laminate) references. Use this when a
  downstream workflow or fab house explicitly requests Altium-style negative
  plane layers.

Both modes are derived from the same `FabView` plane rules and are verified
pixel-identical after rasterizing negative planes against the board profile.

## Feature & Stackup Coverage Matrix

| Domain | ODB++ Files & Records | Details |
| --- | --- | --- |
| **Stackup & Matrix** | `matrix/matrix`, `layers/*/attrlist`, `misc/attrlist`, `misc/userattr` | Full physical stackup (`SIGNAL`, `POWER_GROUND`, `DIELECTRIC`, `SOLDER_MASK`, `SOLDER_PASTE`, `SILK_SCREEN`, coverlays with `ADD_TYPE=COVERLAY`, `DOCUMENT`) with explicit `ID`, `ROW`, `CONTEXT`, `TYPE`, `ADD_TYPE`, `FORM`, `POLARITY`, `.copper_weight`, `.layer_dielectric`, `.board_thickness`, and declared `misc/userattr`. Supports **>32 copper layers (128+ layers)** with no 32-layer cap ([AOD-086](altium_output_differences.md#aod-086)). |
| **Symbols** | `features` `$n` table + `symbols/sym_<n>/{features,attrlist}` | Writes 8 standard ODB++ parametric symbols (`r<d>`, `donut_r<od>x<id>`, `s<w>`, `rect<w>x<h>`, `oval<l>x<w>`, `rect<w>x<h>xr<r>`, `oct<w>x<h>x<c>`, `rect<w>x<h>xc<c>x<corners>`) plus deduplicated local-origin custom surfaces under `symbols/sym_<n>/{features,attrlist}` for trapezoids, arbitrary polygons, arc pads, offset lands, and custom thermals ([AOD-088](altium_output_differences.md#aod-088)). *(The independent clean-room verification reader decodes the full Appendix A parametric table.)* |
| **Board Profile & Rout** | `steps/<step>/profile`, `layers/rout/{features,attrlist}` | Simple CW outer `I` island with edge-touching cutouts folded as notches, strictly interior cutouts written as CCW `H` holes in `profile`, and `rout` cutout paths with waste-side cutter compensation and spec-compliant comma-separated attributes ([AOD-077](altium_output_differences.md#aod-077), [AOD-082](altium_output_differences.md#aod-082)). |
| **Drills & Tools** | `layers/drill*/{features,tools,attrlist}` | Plated, non-plated, and via holes across through, blind, and buried spans; round holes, slotted holes (round-tool `L` strokes), and rectangular/square holes; per-tool `MIN_TOL`/`MAX_TOL`, `TYPE`, and `TYPE2`. |
| **Backdrills, Microvias & Counterholes** | `matrix/matrix`, `layers/drill*/{attrlist,tools,features}` | Real non-zero backdrill spans (`START_NAME != END_NAME`, `ADD_TYPE=BACKDRILL`, `.drill_layer_direction`, `.backdrill_max_depth`, `.backdrill_max_stub_drill`); laser microvias (`.via_type=Laser`, `tools TYPE2=LASER`); counterbores/countersinks (`ADD_TYPE=DUAL_DIAMETER`, accurate `.drill` classification) ([AOD-085](altium_output_differences.md#aod-085)). |
| **Components & Variants** | `layers/comp_+_top/components`, `layers/comp_+_bot/components` | `CMP`, `PRP`, and `TOP` toeprint records with `.comp_height`, `.placement_layer`, variant `.no_pop` on unfitted/DNP components, bottom-side `mirror=M` against shared top-view `PKG`, and `TOP (x, y)` centers locked to exact board copper pad centers ([AOD-084](altium_output_differences.md#aod-084)). |
| **EDA Netlist & Net-Ties** | `steps/<step>/eda/data`, `steps/<step>/eda/shortf`, `steps/<step>/netlists/cadnet/netlist` | `NET`, `SNT` (`TOP`, `VIA`, `TRC`), `FID` (`C`/`L`/`H`), `PKG` (pitch, bounding box, outline, `PIN` records), written even on componentless boards; sanitized net/entity tokens; inner and outer net-tie bridges in `eda/shortf` (`SRTF`); exposed pad/via `cadnet` test-point netlist ([AOD-087](altium_output_differences.md#aod-087)). |
| **Rigid-Flex & Cavities** | `steps/<step>/zones`, `BEND_AREA`, `STIFFENER`, coverlays | Multi-substack `zones` with strictly CW `I` islands, CCW `H` holes, and `LYR` IDs matching `matrix/matrix` `ID=<uid>`; bend area and stiffener layers; coverlays typed as `SOLDER_MASK` + `ADD_TYPE=COVERLAY` ([AOD-086](altium_output_differences.md#aod-086), [AOD-090](altium_output_differences.md#aod-090)). |
| **Panels (`STEP-REPEAT`)** | `steps/<panel>/stephdr`, child `steps/<child>/` | 1-level `STEP-REPEAT` panels with exact floating-point clockwise `ANGLE` (rotated copies decomposed to `NX=1, NY=1` so array pitch never skews) and buildup-symmetry checks for `FLIP=YES` (automatically creating a dedicated flipped child step when a child buildup is asymmetric) ([AOD-078](altium_output_differences.md#aod-078), [AOD-079](altium_output_differences.md#aod-079)). |
| **Document & Virtual Layers** | `layers/<doc>/{features,attrlist}` | Optional non-electrical `DOCUMENT` layers (`KEEPOUT`, `MECHANICAL<n>`, `DRILLDRAWING<n>`) controlled via `document_layers`, plus all 17 board-derived `virtual_layers` written as `CONTEXT=MISC`, `TYPE=DOCUMENT` layers outside the physical `BOARD` stackup and excluded from `eda/data`. |

## Known Altium ODB++ Defects Fixed (`AOD-077`–`AOD-090`)

Every entry below documents a confirmed bug or specification violation in
Altium Designer's ODB++ output that `altium-monkey` fixes by default. See
the [Altium Output Differences (AOD)](altium_output_differences.md#odb)
register for full evidence and BugCrunch references.

| AOD | Altium ODB++ Defect | Altium Monkey Behavior |
| --- | --- | --- |
| [AOD-077](altium_output_differences.md#aod-077) | Space-separated attributes (`;0=2 1=1`) in `rout` feature files | Writes spec-compliant comma-separated attributes (`;0=2,1=1`) |
| [AOD-078](altium_output_differences.md#aod-078) | Panel `STEP-REPEAT` `ANGLE` truncated to integer degrees | Writes exact floating-point clockwise `ANGLE` with `NX=1, NY=1` per rotated copy |
| [AOD-079](altium_output_differences.md#aod-079) | Mirrored embedded board arrays written as `MIRROR=NO` with undeclared `_board_flipped=1` | Writes `FLIP=YES` on symmetric buildups or a dedicated flipped child step when asymmetric |
| [AOD-080](altium_output_differences.md#aod-080) | Metric `UNITS=MM` coordinate and symbol scaling errors | Converts every field from exact integer nm through typed ODB++ unit domains |
| [AOD-081](altium_output_differences.md#aod-081) | Microscopic arcs quantizing with `start == end` into 360° copper shorts | Applies a sweep-aware post-quantization arc guard; genuine full circles split into >= 3 `OC` segments |
| [AOD-082](altium_output_differences.md#aod-082) | Interior cutouts omitted from `profile`; wrong `rout` cutter compensation side | Writes CCW `H` holes in `profile` and waste-side cutter compensation in `rout` |
| [AOD-083](altium_output_differences.md#aod-083) | Self-intersecting surfaces, inverted TrueType boxes, coarse chorded arcs | Writes simple non-self-crossing CW/CCW `S` surfaces from `geometry="plotted"` and exact `OC` arcs |
| [AOD-084](altium_output_differences.md#aod-084) | Bottom `CMP`/`TOP` written with `mirror=N` against shared top-view `PKG` | Writes `mirror=M` on `comp_+_bot` `CMP`/`TOP` records with `TOP (x, y)` locked to board copper pad centers |
| [AOD-085](altium_output_differences.md#aod-085) | Zero-length backdrill spans, non-standard `MICRO_VIA`, mislabeled counterholes | Writes real `START_NAME != END_NAME` `BACKDRILL`, `.via_type=Laser`, and `DUAL_DIAMETER` counterholes |
| [AOD-086](altium_output_differences.md#aod-086) | Dropped inner layers, 32-layer cap, missing coverlays, corrupt `zones` layer IDs | Preserves all stackup layers (128+ layers), `ADD_TYPE=COVERLAY`, and matrix-matched `zones` `LYR` IDs |
| [AOD-087](altium_output_differences.md#aod-087) | Omitted `eda/data` on componentless boards, illegal net tokens, dropped inner net-ties | Always writes `eda/data` when nets/features exist, sanitizes tokens, and writes `eda/shortf` net-ties |
| [AOD-088](altium_output_differences.md#aod-088) | Undeclared user attributes, duplicate attributes, layer-name collisions, missing `symbols/*/attrlist` and `FORM` | Declares all custom attributes in `misc/userattr`, deduplicates `attrlist`, writes `symbols/*/attrlist` and matrix `FORM` |
| [AOD-089](altium_output_differences.md#aod-089) | Deep unpacked folder paths hitting Windows `MAX_PATH` and case collisions | Defaults to `.tgz` container with compact <= 64-char lowercase names and directory safety guards |
| [AOD-090](altium_output_differences.md#aod-090) | Counterclockwise `I` islands in rigid-flex `zones` files | Writes strictly CW `I` islands and CCW `H` holes in `steps/<step>/zones` |

## How the ODB++ Exporter Works Under the Hood

Every ODB++ export — whether invoked via `board.fab().to_odbpp()`,
`write_odbpp(view, ...)`, `acr odbpp`, or the standalone native
`altium-cruncher` binary — runs the same pure, deterministic three-phase
architecture (`FabView` → immutable `OdbJob` IR → lazy streaming ASCII
packaging) with lockstep implementations in Python and native Rust.

### Shared `FabView` → `OdbJob` IR → Streaming ASCII Pipeline

Both implementations consume the exact same normalized `FabView` contract
(`geometry="plotted"`, `copies="steps"`, `variant="fabrication"`,
`edge_cutouts="fold"`), meaning a live board draw and a JSON-round-tripped view
(`FabView.from_json` / `FabView.from_file`) produce byte-identical ODB++ files:

```text
FabView (plotted, steps, fabrication, edge_cutouts=fold)
   │
   ├─► 1. matrix planning   ──► stackup buildup, UID allocation, sanitized <=64-char names
   ├─► 2. profile & rout    ──► CW outer I island (edge notches folded), CCW H holes, waste-side rout
   ├─► 3. layers & symbols  ──► lands/areas/strokes/clears, positive/negative planes, SymbolLibrary
   ├─► 4. drills & tools    ──► plated/NP/via spans, slots, backdrills, microvias, counterholes
   ├─► 5. rigid-flex        ──► MASK layers (RIGID/FLEX/BEND/STIFFENER), coverlays, CW/CCW zones
   ├─► 6. EDA & components  ──► comp_+_top/bot, eda/data (NET/SNT/FID/PKG), eda/shortf, cadnet
   ├─► 7. virtual_layers    ──► optional CONTEXT=MISC DOCUMENT layers (excluded from EDA/cadnet)
   ├─► 8. STEP-REPEAT       ──► 1-level panel flattening, UnifiedMatrix alignment, symmetry-checked FLIP
   │
   ▼
Immutable OdbJob IR
   │
   ├─► 9. file manifest     ──► sorted relative paths paired with lazy LF-only UTF-8 writers
   └─► 10. streaming pack   ──► one file at a time into POSIX ustar .tgz, .zip, or validated directory
```

During stage 3, internal `POWER_GROUND` layers are built either from resolved
`PLANE<n>COPPER` surfaces with `FID C` links (`plane_mode="positive"`) or from
the board profile base surface plus negative `PLANE<n>` void features with
`FID L` links (`plane_mode="negative"`); see
[Internal Plane Polarity](#internal-plane-polarity-positive-vs-negative).

### Origin Shifting & Exact Integer Nanometre Quantization

- **Step origin shifting:** Each step subtracts its board user origin
  `(ox, oy)` in whole integer nanometres before any geometry is serialized.
  `steps/<step>/stephdr` writes `X_ORIGIN=0`, `Y_ORIGIN=0`, `X_DATUM=0`, and
  `Y_DATUM=0`, while recording the original board user origin in declared step
  user attributes (`_board_origin_x`, `_board_origin_y` in `misc/userattr`).
- **Exact integer round-half-to-even arithmetic:** Every numeric value is
  quantized and formatted directly from integer nanometres using exact integer
  division with round-half-to-even tie breaking (`round_div_ticks` /
  `format_ticks`). No floating-point `printf` formatting is used for output
  coordinates or dimensions — eliminating float drift, scientific notation, and
  signed `-0` (always normalized to `0`).
- **Grid quantization:** Imperial `INCH_MM` coordinates quantize onto a
  **2.54 nm** grid (`1e-7 in`, 7 decimal places) via symmetric
  `round_div_even(nm * 50, 127)` so negative coordinates round symmetrically
  (since `127` is odd, `INCH_MM` has no exact half-ties; round-half-to-even
  breaks exact half-ties in even-denominator domains such as `MIL_MICRON` and
  `OZ_MICRON`). Metric `INCH_MM` coordinates quantize onto an exact **1 nm**
  grid (`1e-6 mm`, 6 decimal places). See the
  [per-field unit domain table](#metric-unitsmm-per-field-unit-domains)
  for the complete domain-to-field mapping.

### Rigid Placement Decomposition & Symbol Deduplication

- **Affine decomposition (`M_x^m · R_cw(θ)`):** Every 2D affine placement
  (`GeomAffine2D`) is solved directly into ODB++'s reflection-and-clockwise-rotation
  convention (`det < 0` ⇒ mirrored, orthogonality/unit-scale checked within
  `1e-6`, quadrant snapping within `1e-5°`). Axis-aligned placements use
  compact orientation codes `0..3` (unmirrored `0°/90°/180°/270°` CW) or
  `4..7` (mirrored); arbitrary rotations use `8 <angle>` / `9 <angle>` with
  4-decimal clockwise degrees. Isotropic symbols (`r`, `donut_r`) normalize to
  orient `0`.
- **Standard vs. custom symbol export:** Closed shapes matching any of the 8
  standard ODB++ parametric forms in the
  [Coverage Matrix](#feature-stackup-coverage-matrix) (`r`, `donut_r`, `s`,
  `rect`, `oval`, `rectxr`, `oct`, `rectxc`) use parametric symbol names
  directly. All other shapes under a rigid placement are recentered at a
  deterministic local origin and deduplicated in `SymbolLibrary` by their
  **quantized grid tick signature** (preserving exact coordinate signs, contour
  kinds, and arc directions) into `symbols/sym_<n>/{features,attrlist}`.
  Non-rigid placements (non-uniform scale or shear) automatically fall back to
  inline `S` surface records so geometry is never distorted.

### Sweep-Aware Arc Guard & 2-Tier Deterministic `contour_clean`

Because output quantization can collapse microscopic arcs or introduce
sub-micron self-crossings on raw CAD boundaries, both Python and native Rust run
identical post-quantization arc guards and a 2-tier deterministic contour
sanitizer:

- **Post-quantization arc guards:**
  1. **Dot-radius collapse (`radius <= 50 nm`):** Microscopic stroke arcs
     collapse to a `P` dot of diameter `width + 2 × radius`; degenerate contour
     arcs drop or chord cleanly.
  2. **Tiny-sweep downgrade (`sweep < 1e-4 rad` or quantized `start == end`
     with `sweep < π`):** Downgraded to a straight `L` chord or `P` dot (or
     dropped/chorded inside contours), eliminating the class of Altium bugs
     where tiny arcs quantize into unintended 360° copper shorts
     ([AOD-081](altium_output_differences.md#aod-081)).
  3. **Genuine full-circle preservation:** Explicit full turns or sweeps
     `>= 2π - 1e-4` write closed `A` strokes; inside surfaces, full circles split
     into **4 quadrant `OC` arcs** (and arcs with `sweep > π + 0.01` split into
     2 `OC` sub-arcs) so every contour meets the ODB++ `>= 3` segment rule.
  4. **Huge-radius equidistance guard (`|r1 - r2| > 2,000 nm`):** When
     quantizing a very large-radius arc pushes its start and end radii apart by
     more than `2,000 nm`, the segment degrades safely to a straight `L` / `OS`
     chord.
  5. **Sub-quantum sagitta guard (`sagitta < 20 nm` or
     `|r1 - r2| >= 0.5 × sagitta`):** Ultra-shallow arc edges (such as
     sub-micron crescent slivers between nearly tangent arcs) flatten to
     straight `OS` chords (dropping zero-tick chords) so quantized arc bulge
     can never cross a neighboring edge to form a bowtie.
- **2-tier deterministic `contour_clean`:**
  - **Fast path (zero distortion):** Valid triangles, strictly convex quads,
    and X-sorted sweep-line simple polygons with zero quantized duplicate
    vertices and zero collinear foldbacks — checked with a scale-invariant
    collinearity test `cross² <= 1e-12 · |u|² · |v|²` whenever `u · v < 0` —
    return immediately with exact `OC` arcs preserved untouched.
  - **Repair path (targeted cleanup):** Invoked only when a contour contains
    pinch vertices, hairline foldback spikes, or crossing edges:
    1. Splits quantized pinch vertices into independent loops.
    2. Strips hairline foldback spikes (`sin <= 0.01` and perpendicular offset
       `<= 2,000 nm`).
    3. Uncrosses crossing polylines via an X-sorted sweep-line splitter (up to
       `64` splits per ring).
    4. Classifies resulting simple loops by signed shoelace area into CW
       islands (`I`) and strictly-interior CCW holes (`H`).
    5. Filters micro-slivers: degenerate repair-split satellite islands are
       dropped when `|area| < 1e-4 × dominant_area` **and** bounding-box span
       `<= 50 µm`; secondary holes are kept only when
       `|area| >= 1e-4 × dominant_area` **and** bounding-box span `> 50 µm`
       (dropped when either `|area| < 1e-4 × dominant_area` **or** span
       `<= 50 µm`).
    6. Nudges any hole vertex lying within `5 nm` of its enclosing island
       boundary inward by `1 µm` (`1,000 nm`) along the hole's left normal so
       every `H` contour remains strictly interior.

### Rigid-Flex `zones`, `MASK` Layers & 1-Level `STEP-REPEAT` Panels

- **Rigid-flex stackups:** Multi-substack boards write `CONTEXT=BOARD`,
  `TYPE=MASK` layers with `ADD_TYPE` values `RIGID_AREA`, `FLEX_AREA`,
  `BEND_AREA`, and `STIFFENER`, type coverlays as `SOLDER_MASK` +
  `ADD_TYPE=COVERLAY`, and link `steps/<step>/zones` `LYR` IDs directly to
  `matrix/matrix` `ID=<uid>` with strictly CW `I` islands and CCW `H` holes.
- **1-level `STEP-REPEAT` panels:** Multi-level embedded board hierarchies are
  recursively flattened (`collect_flattened_repeats`) to the single
  `STEP-REPEAT` level allowed by the ODB++ specification. `UnifiedMatrix` aligns
  layer names, ordering, and UIDs across the panel root and all child steps
  (padding any missing layers with empty feature files so every step matches the
  matrix). Rotated placements decompose to `NX=1, NY=1` so array step-pitch
  vectors never skew, and mirrored placements check buildup symmetry
  (`is_flip_symmetric`): symmetric stacks write `FLIP=YES`, while asymmetric
  stacks automatically create a dedicated `<child>_flipped` step with
  reversed stack order and negated clockwise angle.

### EDA Netlist, Components & Net-Ties

- **Deterministic UID cross-referencing (`eda/data`):** Binds every electrical
  feature's deterministic UID to its `LYR` index, `NET`, `SNT` subnet, and
  `FID` reference (`C`/`L`/`H`), writing `eda/data` whenever nets or
  electrical features exist (even on componentless boards).
- **Bottom-side mirroring & toeprint locking (`comp_+_top` / `comp_+_bot`):**
  Writes `mirror=M` on bottom-side components against the shared top-view `PKG`,
  marks unfitted/DNP parts with `.no_pop`, and computes each `TOP (x, y)`
  center directly from the resolved board copper pad center so pin coordinates
  never drift under rotation or mirroring.
- **Net-ties & exposed test points:** Extracts inner- and outer-layer net-tie
  bridges into `eda/shortf` (`SRTF`) and derives `netlists/cadnet/netlist`
  from exposed pads and vias (see the
  [Coverage Matrix](#feature-stackup-coverage-matrix)).

### Deterministic Streaming Container Packaging

`plan_job_files` returns a sorted manifest of `(relative_path, writer)` pairs
so `stream_package_odbpp` serializes and encodes one LF-only UTF-8 file at a
time directly into the container selected in
[Archive Containers](#archive-containers-tgz-zip-directory):

- **`.tgz`:** Sorted `0755` parent directories and `0644` regular files, zeroed
  tar `mtime=0` and UID/GID, zeroed gzip header `mtime=0` and empty filename,
  deflate level `4`.
- **`.zip`:** Sorted entries with fixed timestamp `1980-01-01 00:00:00`, `0644`
  external file attributes, deflate level `4`.
- **`directory`:** Path-segment validation rejecting `..` traversal, absolute
  paths, Windows reserved device names, and NTFS case-insensitive collisions
  before writing.

## Conformance, Read-Back & Parity Verification

ODB++ quality is enforced by an independent verification stack built strictly
without circular self-testing:

- **Independent clean-room ODB++ conformance checker
  (`profile="strict"`):** Zero imports from any ODB++ writer. Implements **85
  distinct rule checks** derived section-by-section from the Siemens
  ODB++Design v8.1 Update 4 specification — covering archive safety,
  naming/NTFS hygiene, LF/UTF-8 text encoding, `misc/info`, `matrix/matrix`
  and drill span validity, `UNITS=INCH`/`MM` field scaling, `stephdr` and
  `STEP-REPEAT` legality, `profile` and `zones` winding/IDs,
  `symbols/*/attrlist`, feature and attribute grammar, arc equidistance,
  CW/CCW contour orientation and Shapely non-self-intersection, drill `tools`,
  and `comp_+_*`/`eda/data`/`shortf`/`cadnet` cross-references. The checker is
  calibrated by **34 adversarial negative spec-mutation tests (plus 3
  conforming container fixtures)** (confirming each rule fires with the exact
  expected code and spec section) plus desktop Altium Designer reference
  exports.
- **Independent clean-room reader & 4,000 DPI tiled raster parity:** A separate
  clean-room ODB++ parser reads `.tgz`, `.zip`, and unpacked directory jobs,
  decodes the full Appendix A parametric symbol table plus custom user symbols,
  expands `STEP-REPEAT` panels, inverts negative planes against the board
  profile, and reconstructs drill tools back to nanometre geometry. Automated
  suites verify analytical read-back geometry within **`100 nm`**, compare
  4,000 DPI tiled Skia rasters against `altium-monkey`'s Gerber X2 and
  Excellon NC drill outputs (**`<= 1 px`**, `0` morphological erosions across
  copper, mask, paste, silkscreen, and through drills), and compare against
  desktop Altium reference Gerbers within **`0.5 mil`** on fabrication layers
  and **`1.0 mil`** on text layers.
- **Synthetic edge-case suites & large-scale board testing:** Dedicated
  synthetic test suites stress painter-order polarity, extreme/microscopic
  arcs, depth-3 nested islands and holes, sub-micron shallow arc crescent
  slivers, 180° collinear foldbacks, rotated and mirrored asymmetric custom
  symbols, far/negative/`-0` coordinates, oblique slots, `UNITS=MM`,
  128-layer copper stacks, asymmetric flipped panels, rigid-flex substacks,
  HDI backdrills/microvias/counterholes, inner/outer net-ties, and
  Unicode/NTFS name collisions. In addition, both the Python and native Rust
  exporters are validated at scale across **hundreds of generated test boards
  and real-world production boards** (over 1,000 strict-checked archives across
  imperial and metric modes) with **zero strict conformance findings** and 100%
  independent read-back success.

## Determinism & Performance

### Determinism & Cross-Language Parity

- **Intra-language archive determinism & `FabView` round-trip equivalence:**
  Repeated runs with the same board and options (and a fixed `creation_date`,
  or the default deterministic epoch) produce identical `.tgz` / `.zip` SHA-256
  digests — sorted archive members, fixed POSIX `ustar` / ZIP timestamps, and
  deterministic UID/symbol ordering — and live `FabView` draws produce
  byte-identical outputs as JSON-round-tripped `FabView` inputs.
- **Python / Native CLI inner-text parity:** Given the same `FabView`, Python
  (`altium_monkey.fab.odbpp`) and the standalone native `altium-cruncher`
  binary write **100% byte-identical inner ASCII files** across every matrix,
  feature, symbol, drill, component, EDA, netlist, and zone file. (Compressed
  `.tgz` containers differ only in DEFLATE encoder bit streams; decompressed
  inner files match byte for byte.)

### Streaming Output & Benchmarks

Both the Python library and the standalone native `altium-cruncher` binary
stream each ODB++ file directly into the `.tgz`, `.zip`, or directory writer
using a sorted manifest and reusable scratch buffers rather than holding the
entire uncompressed ASCII tree in memory at once. Deflate level `4` is used by
default, reducing compression time by ~35–60% on large boards with < 4% archive
size overhead.

Representative end-to-end (`PcbDoc` -> ODB++ `.tgz`, `units="inch"`,
`plane_mode="positive"`) and isolated `FabView` export timings measured on
Windows:

| Board Profile | Features / Inner Files | Python End-to-End | Native CLI End-to-End | Python Isolated ODB++ | Native Isolated ODB++ |
| --- | --- | ---: | ---: | ---: | ---: |
| Small 2-layer board | ~280 / 38 files | ~0.26 s | ~0.05 s | ~6 ms | ~1.5 ms |
| 128-copper-layer stackup | ~3.4k / 532 files | ~0.23 s | ~0.08 s | ~43 ms | ~6.0 ms |
| Custom-symbol-heavy board | ~6.8k / 283 files | ~14.6 s | ~1.09 s | ~3.08 s | ~0.33 s |
| 14-layer production board (~24 MB ASCII) | ~129k / 106 files | ~15.2 s | ~1.69 s | ~3.14 s | ~0.42 s |
| 18-layer high-density board (~81 MB ASCII) | ~239k / 123 files | ~45.8 s | ~4.91 s | ~9.97 s | ~1.37 s |

For high-throughput CI pipelines and dense multi-layer boards, the standalone
native `altium-cruncher` binary (`altium-cruncher odbpp` /
`altium-cruncher fab --odbpp`) runs ~8–10× faster than Python with roughly 3×
lower peak memory while writing byte-identical inner ODB++ ASCII data.

## Related Guides

- [Fab & FabView](fab.md) — unified `Fab` context, `FabOutput`, and `FabView` query API
- [Gerber & NC Drill](gerber.md) — Gerber X2/X1 and Excellon NC drill export (`to_gerbers`, `to_nc_drill`, `acr gerbz`)
- [IPC-2581B](ipc2581.md) — single-file XML fabrication & assembly export (`to_ipc2581`, `acr ipc2581`)
- [Virtual Fab Layers](virtual_layers.md) — all 17 virtual layers and `VirtualLayerOptions`
- [CLI: Fabrication & Outputs](cli/fab.md) — `acr odbpp`, `acr fab`, and `fab.jsonc` workflows
- [`acr odbpp` Command Reference](cli/commands/odbpp.md) — complete CLI flags and examples
- [Altium Output Differences (AOD)](altium_output_differences.md#odb) — detailed `AOD-077`–`AOD-090` register
