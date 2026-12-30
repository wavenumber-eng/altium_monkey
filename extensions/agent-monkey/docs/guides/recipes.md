# Co-Design Recipes

Concrete request payloads for common live Altium workflows. Every JSON block
below is valid copy-paste input for MCP (`tools/call`) or the direct JSON API
(`POST http://127.0.0.1:8770/api/v1/ops/<tool>`).

## 1. Orient in the Live Session

Always start by discovering the focused project, active document, and a compact
project summary before pulling detailed netlists or object queries (8.3 short
paths are expanded automatically, and all tools take full paths):

**`POST /api/v1/ops/get_session`**

```json
{}
```

**`POST /api/v1/ops/get_project_summary`**

```json
{
  "project_path": "C:\\work\\board\\power_board.PrjPcb"
}
```

**`POST /api/v1/ops/list_project_documents`**

```json
{
  "project_path": "C:\\work\\board\\power_board.PrjPcb"
}
```

## 2. Inspect Connectivity and Values Compactly

Use `get_netlist` for connectivity and component values (about 30-40 KB for a
150-part board, including unsaved edits). Reserve `review_live_design` for ERC
violations or full compiled-design dumps.

**`POST /api/v1/ops/get_netlist`**

```json
{
  "project_path": "C:\\work\\board\\power_board.PrjPcb",
  "parameters": ["Value", "Manufacturer Part Number", "Tolerance"],
  "nets": ["+3V3", "GND", "SPI_SCK"],
  "pin_names": true
}
```

## 3. Run Live ERC Review Without Saving

`review_live_design` compiles the project in memory exactly as **Project → Compile**
does — seeing unsaved edits without loading, modifying, or saving any file:

**`POST /api/v1/ops/review_live_design`**

```json
{
  "project_path": "C:\\work\\board\\power_board.PrjPcb",
  "sections": ["violations"]
}
```

## 4. Query Components and Safely Update Parameters

First query components and their child parameters on a sheet:

**`POST /api/v1/ops/query_objects`**

```json
{
  "document_path": "C:\\work\\board\\power.SchDoc",
  "filter": {
    "kinds": ["component", "parameter"],
    "text": "R14"
  }
}
```

Then update a parameter with `expect` (always check `dry_run: true` first when
making bulk changes):

**`POST /api/v1/ops/update_objects`**

```json
{
  "document_path": "C:\\work\\board\\power.SchDoc",
  "dry_run": false,
  "changes": [
    {
      "id": "PRMXQWAB",
      "expect": { "value": "10k" },
      "set": { "value": "10k 1% 0402" }
    }
  ]
}
```

## 5. Leave Schematic Review Markup and Zoom the User to It

Draw a review note and red arrow without affecting electrical connectivity or
`review_live_design`, then pan Altium directly to the objects:

**`POST /api/v1/ops/create_objects`**

```json
{
  "document_path": "C:\\work\\board\\power.SchDoc",
  "units": "mil",
  "objects": [
    {
      "kind": "note",
      "corner1": { "x": 1200, "y": 2400 },
      "corner2": { "x": 2800, "y": 2900 },
      "text": "Check pull-up value on I2C_SCL for 400 kHz rise time."
    },
    {
      "kind": "polyline",
      "points": [
        { "x": 1200, "y": 2650 },
        { "x": 950, "y": 2500 }
      ],
      "arrow": true
    }
  ]
}
```

**`POST /api/v1/ops/show_objects`**

```json
{
  "document_path": "C:\\work\\board\\power.SchDoc",
  "ids": ["<note_id>", "<component_id>"]
}
```

## 6. Draw Tagged Board Assembly Graphics in One Undo Step

Use `ref` and `"@ref"` to create a named board union and all its mechanical-layer
primitives in a single atomic call. Later, query by the union's name to inspect
or delete the whole overlay cleanly:

**`POST /api/v1/ops/create_objects`**

```json
{
  "document_path": "C:\\work\\board\\power_board.PcbDoc",
  "units": "mm",
  "objects": [
    {
      "ref": "marks",
      "kind": "union",
      "name": "Agent Monkey Polarity Marks"
    },
    {
      "kind": "text",
      "layer": "MECHANICAL13",
      "union": "@marks",
      "location": { "x": 10.5, "y": 9.2 },
      "text": "+",
      "height": 1.0,
      "font": "stroke",
      "stroke_width": 0.12
    },
    {
      "kind": "arc",
      "layer": "MECHANICAL13",
      "union": "@marks",
      "center": { "x": 11.684, "y": 9.652 },
      "radius": 0.5,
      "start_angle": 0,
      "end_angle": 360,
      "line_width": 0.15
    }
  ]
}
```

## 7. Edit a Placed PCB Component's Pad & 3D STEP Body In-Place

Query a placed component's child pads and 3D bodies using `filter.parents`, then
update them directly in board coordinates in one `Ctrl+Z` Undo step (the receipt
notes library divergence):

**`POST /api/v1/ops/query_objects`**

```json
{
  "document_path": "C:\\work\\board\\power_board.PcbDoc",
  "units": "mm",
  "filter": {
    "parents": ["{A1B2C3D4-0001-0002-0003-000000000001}"],
    "kinds": ["pad", "body_3d"]
  }
}
```

**`POST /api/v1/ops/update_objects`**

```json
{
  "document_path": "C:\\work\\board\\power_board.PcbDoc",
  "units": "mm",
  "changes": [
    {
      "id": "{A1B2C3D4-0001-0002-0003-000000000010}",
      "expect": { "corner_radius": 0.1, "solder_mask_expansion": 0.05 },
      "set": { "corner_radius": 0.15, "solder_mask_expansion": 0.075 }
    },
    {
      "id": "{A1B2C3D4-0001-0002-0003-000000000020}",
      "expect": { "step_file": "", "location": { "x": 20.0, "y": 15.0 } },
      "set": {
        "step_file": "C:\\work\\models\\U1_QFN32.step",
        "location": { "x": 20.0, "y": 15.0 },
        "rotation_z": 90
      }
    }
  ]
}
```

## 8. Unlock & Edit a Placed Schematic Pin and `text_frame` In-Place

Locked schematic objects can be unlocked and updated in the same `update_objects`
batch. For unset pin IEEE symbols, pass `"NONE"` or `""` in `expect`:

**`POST /api/v1/ops/update_objects`**

```json
{
  "document_path": "C:\\work\\board\\power.SchDoc",
  "units": "mil",
  "changes": [
    {
      "id": "PINQWRTY",
      "expect": { "locked": true, "symbol_outer_edge": "NONE" },
      "set": { "locked": false, "symbol_outer_edge": "CLOCK" }
    },
    {
      "id": "TFABCD12",
      "expect": { "text": "DRAFT" },
      "set": { "text": "REV B - VERIFIED", "line_width_size": "SMALL" }
    }
  ]
}
```

## 9. Synthesize a Custom Schematic Part Directly on the Sheet (`@ref`)

Create a `component`, body shape, pins, and `footprint_link` in one call without
creating a `.SchLib` first (body shapes are automatically ordered behind pins):

**`POST /api/v1/ops/create_objects`**

```json
{
  "document_path": "C:\\work\\board\\power.SchDoc",
  "units": "mil",
  "objects": [
    {
      "kind": "component",
      "ref": "u1",
      "location": { "x": 2000, "y": 2000 },
      "lib_reference": "LOAD_SW",
      "designator": "U?",
      "comment": "TPS22918"
    },
    {
      "kind": "rectangle",
      "parent": "@u1",
      "corner1": { "x": 1800, "y": 1850 },
      "corner2": { "x": 2200, "y": 2150 },
      "color": "#800000",
      "area_color": "#FFFFB0",
      "filled": true
    },
    {
      "kind": "pin",
      "parent": "@u1",
      "location": { "x": 1800, "y": 2050 },
      "length": 200,
      "rotation": 180,
      "designator": "1",
      "name": "VIN",
      "electrical_type": "POWER"
    },
    {
      "kind": "pin",
      "parent": "@u1",
      "location": { "x": 2200, "y": 2050 },
      "length": 200,
      "rotation": 0,
      "designator": "2",
      "name": "VOUT",
      "electrical_type": "POWER"
    },
    {
      "kind": "footprint_link",
      "parent": "@u1",
      "model_name": "SOT-23-6",
      "is_current": true
    }
  ]
}
```

## 10. Pair `altium-monkey` Python (`uv`) With an Embedded WebView Report

For offline custom BOM rollups or analyses not covered by live MCP tools (avoid
Altium `.pas` scripts), run `altium-monkey` read-only on saved files and show
the generated HTML inside Altium with `open_webview` (save open documents first
with `save_documents` if you want unsaved edits on disk, and never overwrite an
open document on disk):

```powershell
uv run --with altium-monkey python generate_cost_report.py `
  --project C:\work\board\power_board.PrjPcb `
  --out C:\work\board\.agent_monkey\reports\cost-rollup.html
```

**`POST /api/v1/ops/open_webview`**

```json
{
  "title": "BOM Cost Rollup",
  "file_path": "C:\\work\\board\\.agent_monkey\\reports\\cost-rollup.html",
  "project_path": "C:\\work\\board\\power_board.PrjPcb"
}
```

## 11. Point-by-Point Routed Trace Impedance, Skew & Fab Solder-Mask Audit

Combine `get_layer_stack`, `query_objects`, `evaluate_impedance` (using
multi-layer `batch_sweeps` and `stackup_overrides`), and `manage_layer_stack`
(`render_diagram`) to profile actual routed high-speed segments against fab
tolerances and compute true per-layer propagation delay/skew — without modifying
the board:

1. Read the physical stackup and roughness settings:

**`POST /api/v1/ops/get_layer_stack`**

```json
{
  "document_path": "C:\\work\\board\\power_board.PcbDoc",
  "units": "mm",
  "include_lsm_details": true
}
```

2. Pull the routed tracks on the high-speed pair:

**`POST /api/v1/ops/query_objects`**

```json
{
  "document_path": "C:\\work\\board\\power_board.PcbDoc",
  "units": "mm",
  "filter": {
    "kinds": ["track", "arc", "via"],
    "nets": ["USB_DP", "USB_DN"]
  }
}
```

3. Evaluate every distinct `(layer, width, gap, reference plane)` segment plus
   fab solder-mask corners in a single Simbeor call:

**`POST /api/v1/ops/evaluate_impedance`**

```json
{
  "mode": "forward",
  "units": "mm",
  "document_path": "C:\\work\\board\\power_board.PcbDoc",
  "layer": "TOP",
  "is_diff_pair": true,
  "trace_width": 0.148,
  "diff_pair_gap": 0.127,
  "target_ohm": 90.0,
  "use_solder_mask": true,
  "batch_sweeps": [
    { "label": "bga_neckdown", "layer": "TOP", "trace_width": 0.11, "diff_pair_gap": 0.10 },
    { "label": "mid1_stripline", "layer": "MID1", "trace_width": 0.13, "diff_pair_gap": 0.127 },
    { "label": "split_plane_gap", "layer": "TOP", "ref_bottom_layer": "PWR2", "trace_width": 0.148, "diff_pair_gap": 0.127 },
    { "label": "jlc_mask_model", "stackup_overrides": [{ "layer": "Top Solder", "dielectric_constant": 3.8, "loss_tangent": 0.02 }] }
  ]
}
```

4. Multiply each segment's length by its solved `propagation_delay_ns_per_m`
   to get true phase-matched delay and P/N skew, render the board stackup PNG
   with `manage_layer_stack(action: "render_diagram", diagram_kind: "board_stackup")`,
   and present the results in an interactive WebView report (`open_webview`)
   with clickable `altium://net/USB_DP` links.

## 12. Closed-Loop Controlled-Impedance Authoring

Solve target trace geometry with Simbeor first, commit the impedance profile to
Altium's Layer Stack Manager, bind a matching `DIFFERENTIAL_PAIRS_ROUTING`
design rule, and verify with `run_drc`:

**`POST /api/v1/ops/evaluate_impedance`** *(find width for 90 Ω differential)*

```json
{
  "mode": "reverse_width",
  "units": "mm",
  "document_path": "C:\\work\\board\\power_board.PcbDoc",
  "layer": "TOP",
  "is_diff_pair": true,
  "diff_pair_gap": 0.127,
  "target_ohm": 90.0
}
```

**`POST /api/v1/ops/manage_layer_stack`** *(create profile, set trace mode, compute)*

```json
{
  "document_path": "C:\\work\\board\\power_board.PcbDoc",
  "action": "create_impedance_profile",
  "units": "mm",
  "name": "USB_90",
  "profile_type": "DIFFERENTIAL",
  "target_ohm": 90.0,
  "tolerance_percent": 10.0
}
```

Then configure the `TOP` layer trace (`action: "update_trace_impedance"`,
`units: "mm"`, `profile: "<id>"`, `layer: "TOP"`, `calc_mode: "TRACE_WIDTH"`,
`diff_pair_gap: 0.127` — which auto-recomputes via Simbeor; call
`action: "compute_impedance"` afterward if you edit stackup layers separately),
bind the returned `profile.id` in `manage_design_rules`
(`settings: { "impedance_driven": true, "impedance_profile_id": "<id>" }`), and
run `run_drc`.

## 13. Brand-New Project Headless Schematic-to-PCB ECO (`update_pcb`)

Create a fresh `.PrjPcb` + `.SchDoc` + `.PcbDoc`, synthesize components and
wires on the schematic, save the newly created files once so WorkspaceManager
can resolve them on disk, preview and apply the headless ECO (Altium Designer
25+), and verify full sync with `compare_sch_pcb`:

1. Create the project and documents (`create_project`, then `create_document`
   with `kind: "sheet"` and `kind: "board"`), and populate schematic components
   (with valid `footprint_link`s) and wires via `create_objects` (running
   `annotate_schematics` if any `?` designators exist).
2. Save the new documents to disk once:

**`POST /api/v1/ops/save_documents`**

```json
{
  "project_path": "C:\\work\\new_board\\NewBoard.PrjPcb"
}
```

3. Preview and validate ECO modifications without mutating the PCB:

**`POST /api/v1/ops/update_pcb`**

```json
{
  "project_path": "C:\\work\\new_board\\NewBoard.PrjPcb",
  "dry_run": true,
  "include_rooms": false
}
```

4. Execute the validated ECO headlessly (zero modal dialogs; PCB remains
   unsaved in memory):

**`POST /api/v1/ops/update_pcb`**

```json
{
  "project_path": "C:\\work\\new_board\\NewBoard.PrjPcb",
  "dry_run": false,
  "include_rooms": false
}
```

5. Confirm full schematic-to-PCB sync (`is_in_sync: true`, empty
   `unlinked_on_pcb`):

**`POST /api/v1/ops/compare_sch_pcb`**

```json
{
  "project_path": "C:\\work\\new_board\\NewBoard.PrjPcb"
}
```

## 14. Link Unlinked PCB Components Headlessly (`link_components`)

When `compare_sch_pcb` reports entries in `unlinked_on_pcb` (PCB components
with blank `SourceUniqueId`), preview and apply component links in one `Ctrl+Z`
Undo step (works on AD 24.10–26.12) before running `update_pcb`:

**`POST /api/v1/ops/link_components`** *(preview)*

```json
{
  "project_path": "C:\\work\\board\\power_board.PrjPcb",
  "dry_run": true,
  "match_by_designator": true,
  "overwrite_existing_links": false
}
```

**`POST /api/v1/ops/link_components`** *(apply, with an optional explicit pairing)*

```json
{
  "project_path": "C:\\work\\board\\power_board.PrjPcb",
  "dry_run": false,
  "match_by_designator": true,
  "explicit_links": [
    {
      "designator": "U1",
      "pcb_id": "{A1B2C3D4-0001-0002-0003-000000000001}"
    }
  ]
}
```

## 15. Clean Project & Document Lifecycle (Create → Compile → Save → Close)

Drive a project cleanly from creation through compilation, saving, detaching a
temporary sheet, and non-modal closing without leaving leaked Free Documents or
unsaved-changes popups:

1. Create and focus the empty project (`create_project`, then `focus_project`
   with `open_document: false` if needed) and add sheets/boards with
   `create_document`.
2. Compile headlessly and inspect errors/warnings without stealing focus to the
   Messages panel:

**`POST /api/v1/ops/compile_project`**

```json
{
  "project_path": "C:\\work\\new_board\\NewBoard.PrjPcb",
  "force": true,
  "include_violations": true,
  "max_violations": 100
}
```

3. Save all modified open projects, child documents, and Free Documents at once:

**`POST /api/v1/ops/save_documents`**

```json
{
  "all_open": true
}
```

4. Detach an obsolete sheet cleanly (closes its tab first so it does not leak
   into Free Documents, and leaves the file intact on disk):

**`POST /api/v1/ops/remove_document`**

```json
{
  "project_path": "C:\\work\\new_board\\NewBoard.PrjPcb",
  "document_path": "C:\\work\\new_board\\Scratch.SchDoc",
  "close_if_open": true,
  "unsaved_changes": "refuse"
}
```

5. Close the project cleanly (defaults to `unsaved_changes: "refuse"`, or pass
   `"save"` / `"discard"`):

**`POST /api/v1/ops/close_project`**

```json
{
  "project_path": "C:\\work\\new_board\\NewBoard.PrjPcb",
  "unsaved_changes": "save"
}
```
