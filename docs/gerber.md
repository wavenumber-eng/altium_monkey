# Gerber (X2/X1) & NC Drill

`altium-monkey` and `altium-cruncher` (`acr`) emit **Ucamco Gerber Layer Format
Specification 2026.05** (Gerber X2 by default, plus plain RS-274X Gerber X1
compatibility) and **Excellon 2:4 metric NC Drill** files directly from the
shared [`FabView`](fab.md) pipeline (`geometry="plotted"`, `copies="flatten"`,
`variant="fabrication"`).

Both the Python library (`Fab.to_gerbers`, `Fab.to_nc_drill`) and the
standalone native `altium-cruncher` CLI (`acr gerbz`, `acr fab`) share the same
normalized `FabView` lowering engine, fixing confirmed Altium Gerber and
Excellon defects by default while preserving clean comparison options when you
need to match Altium Designer directly.

## Quick Start

### Python API

```python
from altium_monkey import AltiumPcbDoc
from altium_monkey.fab import CutoutLayerOptions, VirtualLayerOptions

board = AltiumPcbDoc.from_file("board.PcbDoc")

# Shared Fab context (reuses one FabView draw across Gerber, NC drill, IPC-2581, ODB++, SVG)
fab = board.fab(variant="A")

# Default Gerber X2 (6-decimal mm, 1 nm grid) + Excellon NC drill + board-edge rout
gerbers = fab.to_gerbers()
drill = fab.to_nc_drill()

gerbers.write("out/gerbers")
drill.write("out/gerbers")

# Selective film set, custom extensions, and virtual fab layers
curated = fab.to_gerbers(
    x2_attributes=True,
    keepout=True,
    profile=True,
    pad_masters=False,
    drill_guide=False,
    drill_drawing=True,
    mechanical_layers=("used",),
    extensions={
        "PROFILE": "GKO_OUTLINE",  # FabView layer key
        "GTO": "GTO_SILK",         # Altium default extension key
        "CUTOUTS": "GCU",          # virtual layer key
    },
    virtual_layers=("CUTOUTS", "PIN1_TOP", "DIODES_TOP", "ASSEMBLY_OUTLINES_TOP"),
    profile_cutouts=True,
    virtual_options=VirtualLayerOptions(
        cutouts=CutoutLayerOptions(hatch_pitch_mm=1.0, label="CUTOUT"),
    ),
)
curated.write("out/gerbers_curated", overwrite=True)

# One-call shortcuts on AltiumPcbDoc (Tier 1 context + Tier 2 options together)
x1_gerbers = board.to_gerbers(variant="A", x2_attributes=False, decimal_digits=4)
x1_drill = board.to_nc_drill(variant="A", board_edge_rout=False)
```

For custom pipelines that already hold a plotted `FabView` (including a view
reloaded via `FabView.from_json` / `FabView.from_file`), lower individual
layers directly with `write_gerber`, `write_gerber_profile`, and
`write_nc_drill`:

```python
from altium_monkey.fab.gerber import write_gerber, write_gerber_profile
from altium_monkey.fab.drill import write_nc_drill

view = fab.view(geometry="plotted", copies="flatten", variant="fabrication")
top_film = write_gerber(view, "TOP", x2_attributes=True, decimal_digits=6)
profile_film = write_gerber_profile(view, x2_attributes=True)
drill_files = write_nc_drill(view)
```

### CLI (`acr gerbz` / `acr fab`) & `fab.jsonc`

Both `acr` (Python CLI) and the standalone native `altium-cruncher` binary
expose `gerbz` (Gerber + NC drill only) and `fab` (full configured fabrication
package):

```powershell
# Generate a starter fab.jsonc with documented Gerber, NC drill, and virtual-layer defaults
acr fab --init-config --config fab.jsonc

# Emit Gerber X2 + Excellon NC drill into out/gerbers/gerbers/
acr gerbz board.PcbDoc -o out/gerbers

# Emit plain Gerber X1 without X2 attributes and skip NC drill for one run
acr gerbz project.PrjPcb --config fab.jsonc --x1 --no-drill -o out/gerbers_x1

# Enable Altium's full OutJob plot set (pad masters, drill guide/drawing, Mechanical 1..32)
acr gerbz board.PcbDoc --altium-reference -o out/gerbers_ref

# Combined fabrication package: Gerbers + NC drill + IPC-2581B + ODB++
acr fab project.PrjPcb --ipc2581 --odbpp -o out/fab
```

Configure Gerber X2/X1, film toggles, custom extensions, virtual layers, and NC
drill persistently in `fab.jsonc` (`fab_config.a0`):

```jsonc
{
  "schema": "fab_config.a0",
  "outputs": {
    "gerbers": true,
    "nc_drill": true,
    "ipc2581": false,
    "odbpp": false
  },
  "gerbers": {
    "x2_attributes": true,
    "keepout": true,
    "profile": true,
    "pad_masters": false,
    "drill_guide": false,
    "drill_drawing": false,
    "mechanical_layers": [],         // [], ["used"], ["altium"], or explicit keys
    "extensions": {
      // Accepts either FabView layer keys ("PROFILE", "CUTOUTS")
      // or Altium default extensions ("GTL", "GTO", "GM"):
      "PROFILE": "GKO"
    },
    "virtual_layers": [
      "CUTOUTS",
      "PIN1_TOP",
      "DIODES_TOP",
      "ASSEMBLY_OUTLINES_TOP",
      "ASSEMBLY_DESIGNATORS_TOP"
    ]
  },
  "nc_drill": {
    "board_edge_rout": true
  }
}
```

When run through `acr fab` or `acr gerbz`, Gerber and NC drill files are
written under `<output>/gerbers/` and summarized in `<board>.fab-report.json`.
See [`acr gerbz`](cli/commands/gerbz.md), [`acr fab`](cli/commands/fab.md), and
[CLI: Fabrication & Outputs](cli/fab.md) for the complete flag reference.

## Gerber X2 vs. Gerber X1

### Gerber X2 Defaults (Recommended for Fabrication)

By default (`x2_attributes=True`, `decimal_digits=6`), every Gerber file
conforms to **Ucamco Gerber Layer Format Specification 2026.05**:

- **Format & grid (`%FSLAX46Y46*%`, `%MOMM*%`):** Absolute millimetre
  coordinates with leading zeros omitted and 6 decimal places — an exact
  **1 nm grid** with no deprecated `G70`/`G71` commands.
- **File attributes (`%TF...*%`):**
  - `.FileFunction` — typed layer role and physical stack index
    (`Copper,L<n>,Top|Inr|Bot`, `,Plane` on negative planes,
    `Soldermask,Top|Bot`, `Paste,Top|Bot`, `Legend,Top|Bot`, `Pads,Top|Bot`,
    `Drillmap`, `Profile,NP`, `OtherDrawing,<Display Name>` for virtual layers,
    or `Other,<layer name>`).
  - `.FilePolarity` — `Positive` for copper, paste, silkscreen, profile, and
    virtual layers; `Negative` for solder mask opening films and negative
    internal planes.
  - `.SameCoordinates` — one shared GUID tying every film in a `to_gerbers()`
    call to a single coordinate frame.
  - `.GenerationSoftware` and `.CreationDate` — generator identity and shared
    ISO 8601 UTC timestamp.
- **Object attributes (`%TA...*%`):**
  - `.AperFunction` — pad/feature roles (`SMDPad,CuDef`, `ComponentPad`,
    `ViaPad`, `WasherPad`, `AntiPad`, `ThermalReliefPad`, `Conductor`,
    `NonConductor`, `Material`, `Profile`).
  - `.N` — copper net name on every copper feature.
  - `.P` — `<designator>,<pin>` on outer component copper pads.
  - `.C` — component designator on every component land.
- **Every copper pad flashed:** Round (`C`), rectangle (`R`), obround (`O`),
  exact aperture macros (`AM`) for rotated/rounded/polygonal lands, and block
  apertures (`AB`) only for custom arc pads or >5,000-vertex polygons.

### Plain Gerber X1 & Altium Comparison Mode

Legacy CAM setups or direct diffs against Altium Designer reference exports can
step down cleanly using explicit options:

| Option | Default (Ucamco 2026.05) | Legacy / Altium Match | Meaning |
| --- | --- | --- | --- |
| `x2_attributes` | `True` | `False` | Omit `%TF`/`%TA`/`%TD` Gerber X2 attributes (plain RS-274X X1; [AOD-004](altium_output_differences.md#aod-004)) |
| `decimal_digits` | `6` (1 nm) | `4` (100 nm) | Millimetre decimal precision (`0`–`9`; `4` matches Altium's `%FSLAX44Y44*%` grid) |
| `degenerate_strokes` | `"draw"` | `"omit"` | `"draw"` emits zero-length strokes as disks ([AOD-001](altium_output_differences.md#aod-001)); `"omit"` matches Altium |

See the [Gerber Contract](format_contracts/gerber.md) for the complete X2
attribute table, aperture form mapping, and contour hygiene rules.

## Layer Selection, Custom Extensions & Virtual Layers

### Gerber Options Reference (`GerberOptions` / `FabGerberOptions`)

| Option | Default | Values | Meaning |
| --- | --- | --- | --- |
| `x2_attributes` | `True` | `bool` | Emit Gerber X2 `%TF`/`%TA` file and object attributes |
| `decimal_digits` | `6` | `0`–`9` | Millimetre decimal places (`6` = 1 nm grid) |
| `datum` | `"user"` | `"user"`, `"absolute"` | Coordinate origin: board user origin or source absolute zero |
| `offset_nm` | `(0, 0)` | `(int, int)` | Additional `(x, y)` coordinate shift in nanometres |
| `stem` | board stem | `str` | Base filename stem (`<stem>.<ext>`) |
| `same_coordinates` | auto GUID | `str` | Explicit `.SameCoordinates` GUID shared across the file set |
| `creation_date` | now (UTC) | ISO 8601 `str` | Timestamp with timezone written to `%TF.CreationDate` |
| `degenerate_strokes` | `"draw"` | `"draw"`, `"omit"` | Draw zero-length strokes as disks ([AOD-001](altium_output_differences.md#aod-001)) or omit |
| `unconnected_inner_lands` | `"draw"` | `"draw"` | Keeps unconnected inner-layer lands (`"omit"` is reserved) |
| `keepout` | `True` | `bool` | Emit the Keep-Out layer film (`.GKO`) |
| `profile` | `True` | `bool` | Emit the board profile film (`.GM`) |
| `pad_masters` | `True` | `bool` | Emit top and bottom pad master films (`.GPT`, `.GPB`) |
| `drill_guide` | `True` | `bool` | Emit per-drill-pair drill guide films (`.GG<n>`) |
| `drill_drawing` | `True` | `bool` | Emit per-drill-pair drill drawing films (`.GD<n>`) |
| `mechanical_layers` | Altium OutJob set | `[]`, `["used"]`, selectors | Omitted reproduces Altium's Mechanical 1..32 plot set; `[]` emits none; `["used"]` emits every used mechanical layer; explicit tokens (`["MECHANICAL8", "GM13", "15"]`) emit only those layers |
| `extensions` | `{}` | `dict[str, str]` | Dual-key extension overrides accepting either `FabView` layer keys (`"TOP"`, `"PROFILE"`, `"KEEPOUT"`, `"MECHANICAL8"`, `"CUTOUTS"`) or Altium default extensions (`"GTL"`, `"GM"`, `"GKO"`, `"GM8"`, `"GCU"`); leading `.` is stripped |
| `virtual_layers` | `()` | sequence of keys | Any subset of the 17 [virtual fab layers](virtual_layers.md) (`CUTOUTS`, `PIN1_*`/`POLARITY_*`, `DIODES_*`, `CAPACITORS_*`, `INDUCTORS_*`, `RESISTORS_*`, `ASSEMBLY_OUTLINES_*`, `ASSEMBLY_DESIGNATORS_*`, `PAD_LABELS_*`) |
| `profile_cutouts` | `False` | `bool` | Draw hatched `"CUTOUT"` callout labels directly onto the `.GM` profile film instead of solid-filling interior cutouts |
| `virtual_options` | `None` | `VirtualLayerOptions` | Keyword-only styling, visibility, font, and DNP mode options shared with IPC-2581B, ODB++, and SVG |

> **CLI (`fab.jsonc`) vs. Python defaults:** `Fab.to_gerbers()` defaults to
> Altium's full OutJob film set (`pad_masters=True`, `drill_guide=True`,
> `drill_drawing=True`, Mechanical 1..32) so Python callers get full reference
> parity out of the box. `acr fab` / `acr gerbz` (`fab.jsonc`) default to a
> clean manufacturing set (`pad_masters: false`, `drill_guide: false`,
> `drill_drawing: false`, `mechanical_layers: []`); pass `--altium-reference`
> on the CLI whenever you want the full Altium OutJob plot set.

### Virtual Fab Layers in Gerber

Every requested virtual layer lowers as pure monochrome positive Gerber
geometry (`.FilePolarity=Positive`, `.FileFunction=OtherDrawing,<Display Name>`)
with dedicated default extensions (`.GCU`, `.GP1T`/`.GP1B`, `.GDT`/`.GDB`,
`.GCT`/`.GCB`, `.GLT`/`.GLB`, `.GRT`/`.GRB`, `.GAT`/`.GAB`, `.GADT`/`.GADB`,
`.GPLT`/`.GPLB`). All default extensions can be remapped via `extensions={...}`.
See [Virtual Fab Layers](virtual_layers.md) for the complete 17-layer list,
`ComponentVisibilityPolicy`, `dnp_mode`, and pure geometric `knockout=True`.

## Excellon NC Drill (`to_nc_drill`)

`fab.to_nc_drill()` emits standard **Excellon 2:4 metric** (`METRIC,TZ` /
4 decimal places of a millimetre) files split per drill-pair span and hole
category, matching Altium's reference naming:

| `FabFile.role` | Default Filename Pattern | Contents |
| --- | --- | --- |
| `"round"` | `<stem>-Plated.TXT`, `<stem>-NonPlated.TXT` *(extra spans: `.TX1`, `.TX2`, …)* | Round plated and non-plated through, blind, buried, and backdrill holes with tool table (`T01C...`) |
| `"slot"` | `<stem>-SlotHoles.TXT`, `<stem>-NonPlated-SlotHoles.TXT` | Routed slot holes (`G85` strokes) split by plating |
| `"square"` | `<stem>-SquareHoles.TXT`, `<stem>-NonPlated-SquareHoles.TXT` | Square milled/punched holes |
| `"rect"` | `<stem>-RectHoles.TXT`, `<stem>-NonPlated-RectHoles.TXT` | Rectangular milled/punched holes |
| `"counterhole"` | `<stem>-CounterHoles.TXT` | Counterbore and countersink drill pairs |
| `"board_edge_rout"` | `<stem>-BoardEdgeRout.TXT` | Tool-compensated board-edge and cutout rout paths (derived from `FabView`'s `ROUT` key) |

Each `FabFile` in the returned `FabOutput` exposes `file.role`, `file.plated`,
and `file.span` (start/end layer name pair) so downstream scripts can classify
drill files without parsing filenames.

### NC Drill Options Reference (`NcDrillOptions` / `FabNcDrillOptions`)

| Option | Default | Values | Meaning |
| --- | --- | --- | --- |
| `stem` | board stem | `str` | Base filename stem |
| `datum` | `"user"` | `"user"`, `"absolute"` | Coordinate origin matching Gerber (`"user"` or `"absolute"`) |
| `offset_nm` | `(0, 0)` | `(int, int)` | Additional `(x, y)` coordinate shift in nanometres |
| `decimal_digits` | `4` | `int` | Millimetre decimal places (`4` = Excellon 2:4 metric, 100 nm grid) |
| `board_edge_rout` | `True` | `bool` | Emit `<stem>-BoardEdgeRout.TXT` from the board profile and interior cutouts |
| `board_edge_rout_tool` | `5080000` | `int` (nm) | Cutter diameter in nanometres (default `5,080,000 nm` = 200 mil, matching Altium) |

## Datum, Origin & Panels

- **`datum="user"` *(default)* vs. `datum="absolute"`:** `"user"` subtracts
  the board's user origin (`view.board().origin`) so coordinates match Altium's
  user-origin fabrication plots. `"absolute"` preserves Altium's raw workspace
  coordinate origin.
- **`offset_nm=(dx, dy)`:** Adds an explicit whole-nanometre translation after
  datum selection — keep `datum` and `offset_nm` identical across
  `to_gerbers()` and `to_nc_drill()` so copper and drill files stay locked in
  exact registration.
- **Panels (`EmbeddedBoards6`):** Gerber and NC drill use `copies="flatten"`,
  expanding one level of embedded board arrays (mirroring swaps top/bottom
  layers and reverses inner stack order), writing only used inner copper films
  ([AOD-062](altium_output_differences.md#aod-062)), and reporting missing or
  nested panel children in `diagnostics` without aborting
  ([AOD-040](altium_output_differences.md#aod-040),
  [AOD-043](altium_output_differences.md#aod-043)).

## Key Altium Gerber & NC Drill Defects Fixed

Every entry below documents a confirmed bug or specification violation in
Altium Designer's Gerber or NC Drill output that `altium-monkey` fixes by
default. See the [Altium Output Differences (AOD)](altium_output_differences.md)
register for complete evidence.

| AOD | Altium Gerber / NC Drill Defect | Altium Monkey Behavior |
| --- | --- | --- |
| [AOD-001](altium_output_differences.md#aod-001) | Zero-length strokes and zero-radius arcs silently dropped | Emits zero-length strokes as flashed disks of their width (`degenerate_strokes="omit"` reproduces Altium) |
| [AOD-003](altium_output_differences.md#aod-003) | Zero-size apertures and zero-width strokes written illegally | Omits zero-size features cleanly with structured diagnostics |
| [AOD-004](altium_output_differences.md#aod-004) | Legacy 4-decimal X1 default without X2 metadata | Defaults to Ucamco 2026.05 Gerber X2 on a 1 nm 6-decimal mm grid (`x2_attributes=False, decimal_digits=4` for X1) |
| [AOD-005](altium_output_differences.md#aod-005) / [AOD-063](altium_output_differences.md#aod-063) | Coordinates past 32-bit Gerber range overflow or wrap | Skips out-of-range primitives cleanly with `gerber_coordinate_out_of_range` diagnostics |
| [AOD-008](altium_output_differences.md#aod-008) | Pad mask/paste shapes dropped when no board region lies underneath | Draws pad mask/paste shapes reliably (`mask_shapes_without_region="omit"` matches Altium) |
| [AOD-014](altium_output_differences.md#aod-014) | Backdrill start-layer pad lands and mask openings missing | Draws backdrill start lands and mask openings (`backdrill_start_lands="omit"` matches Altium) |
| [AOD-022](altium_output_differences.md#aod-022) | Drill tables overlap inside drill drawing films | Lays out drill drawing tables cleanly without overlap |
| [AOD-036](altium_output_differences.md#aod-036) / [AOD-059](altium_output_differences.md#aod-059) | Sub-100 nm region spikes and self-crossing contours | Prunes sub-100 nm slivers and splits self-crossing contours into valid non-zero-winding simple loops |
| [AOD-037](altium_output_differences.md#aod-037) / [AOD-039](altium_output_differences.md#aod-039) | Zero-length pad slots in drill guides / circular slots in NC drill | Heals degenerate slot length cleanly across drill guides and Excellon output |
| [AOD-042](altium_output_differences.md#aod-042) | Keepout-flagged text leaking onto silkscreen/copper films | Omits Keepout-flagged text off Keep-Out (`keepout_texts="draw"` matches Altium) |
| [AOD-060](altium_output_differences.md#aod-060) | Board-edge rout arcs broken when saved vertices drift from saved angles | Reconciles arc endpoints cleanly for valid board-edge rout toolpaths |
| [AOD-062](altium_output_differences.md#aod-062) | Empty unused inner copper films emitted on embedded panels | Emits only inner copper/plane films actually used by the panel and its children |

## Related Guides

- [Fab & FabView](fab.md) — unified `Fab` context, `FabOutput`, and `FabView` query API (including opt-in experimental `.with_repour_polygons(True)` / `--repour`)
- [DRC, Timing & Semantic Polygon Repour (Experimental)](drc_and_pour.md) — first-release 15-rule DRC, 3D Z-stack timing, and semantic signal-layer polygon repour
- [IPC-2581B](ipc2581.md) — single-file XML fabrication & assembly export (`to_ipc2581`, `acr ipc2581`)
- [ODB++](odbpp.md) — ODB++ export (`to_odbpp`, `acr odbpp`)
- [Virtual Fab Layers](virtual_layers.md) — all 17 virtual layers and `VirtualLayerOptions`
- [Gerber Format Contract](format_contracts/gerber.md) — Ucamco 2026.05 attribute and contour specification
- [CLI: Fabrication & Outputs](cli/fab.md) — `acr gerbz`, `acr fab`, and `fab.jsonc` workflows
- [`acr gerbz` Command Reference](cli/commands/gerbz.md) — complete CLI flags and examples
- [Altium Output Differences (AOD)](altium_output_differences.md) — full `AOD-001`–`AOD-091` register
