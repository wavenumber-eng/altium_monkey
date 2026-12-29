# PCB Layout, Routing, Board Outline & Stackup

Agent Monkey lets an agent edit live Altium PCB documents (`.PcbDoc`) through
the same unified Object API (`query_objects`, `create_objects`,
`update_objects`, `delete_objects`) plus `create_document` (`kind: "board"`) and
`repour_polygons`.

Every object edit runs inside a single Altium board Undo step (`Ctrl+Z` reverts
the entire batch, aside from the Altium exceptions listed in
[Unified Object Model](object-model.md#actions-outside-altium-undo)),
refreshes net connectivity and ratsnest automatically, and never auto-saves your
board.

---

## Creating a New Board

Use `create_document` with `kind: "board"` to create a new `.PcbDoc` in memory
and attach it to an open project:

```json
{
  "project_path": "C:\\Designs\\PowerStage\\PowerStage.PrjPcb",
  "file_name": "PowerStage.PcbDoc",
  "kind": "board"
}
```

---

## Placing Components (From a Library or Directly on the Board)

### 1. Place From a Library

Reference a footprint in an open or on-disk `.PcbLib` (including any starter
footprint under `libraries/footprints/`):

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "units": "mm",
  "objects": [
    {
      "kind": "component",
      "designator": "R1",
      "comment": "10k",
      "footprint": "R0603_MD",
      "library": "C:\\Designs\\PowerStage\\libraries\\footprints\\R0603_MD.PcbLib",
      "location": { "x": 20, "y": 15 },
      "rotation": 90,
      "side": "top"
    }
  ]
}
```

### 2. Build a Part Directly on the Board

You can also build a component directly on the board without a `.PcbLib` by
pairing a `component` (`ref`) with child `pad`, `track`, `arc`, `text`, `fill`,
`region`, and `body_3d` primitives (`parent: "@<ref>"`) in one `create_objects`
call. Supply child primitive coordinates **relative to the parent component's
`location`** (just like in a `.PcbLib` footprint); `query_objects` reads them
back in board coordinates.

### ECO Metadata, Parameters & Pad Nets on Create (`create_objects`)

When creating a PCB `component` (either library-backed or inline with `@ref`
child pads), you can populate ECO provenance, user parameters, and pad-to-net
assignments atomically in the same Undo step:

- **`parameters` (`Record<string>`):** Key-value user parameters attached to
  the new PCB component (e.g., `MPN`, `Tolerance`, `PIN1_PAD`).
- **`pad_nets` (`Record<string>`):** Maps pad designators (e.g., `"1"`, `"2"`)
  to net names (e.g., `"VIN_12V"`, `"GND"`). Applied after all inline child
  pads are created so both library-backed footprints and `@ref` inline pads
  work; missing nets are created automatically and board connectivity/ratsnest
  is refreshed. Unknown pad designators fail the batch cleanly with rollback.
- **ECO source fields:** `source_unique_id`, `source_hierarchical_path`,
  `source_component_library`, `source_lib_reference`,
  `source_footprint_library`, and `description`.

### Headless ECO Sync & Component Linking (`update_pcb`, `link_components`)

Rather than placing every board part manually on schematic-driven projects, run
`update_pcb` to execute Altium's Schematic-to-PCB ECO headlessly on Altium
Designer 25+ (save newly created `.PrjPcb`/`.SchDoc`/`.PcbDoc` documents first
with `save_documents`, preview with `dry_run: true`, then apply with
`dry_run: false`). When linking existing board parts that were created without
a `source_unique_id` (flagged in `compare_sch_pcb`'s `unlinked_on_pcb` list),
run `link_components` (AD 24.10–26.12, single `Ctrl+Z` Undo step) before
running `update_pcb`. See
[ECO, Design Rules, PCB Classes, DRC & Variants](verification-and-project.md#headless-schematic-to-pcb-eco-component-linking-update-pcb-link-components-compare-sch-pcb)
for the full workflow and options.

### Moving, Rotating, Flipping, Parameters & Locking

Use `update_objects` with `expect` checks on `component` objects to change
`location`, `rotation`, `side` (`"top"` / `"bottom"`), `locked`,
`primitives_locked`, `designator_visible`, `comment_visible`, `designator`,
`comment`, `description`, `footprint`, `source_unique_id`,
`source_hierarchical_path`, `source_component_library`, `source_lib_reference`,
`source_footprint_library`, `parameters`, `remove_parameters`, or `union`.

- **`parameters` & `remove_parameters`:** `parameters` is a key-value patch
  (`Record<string>`) merged onto the PCB component's user parameters
  (`expect.parameters` gives the current value for each key in `set.parameters`,
  using `""` when absent). `remove_parameters` takes an array of parameter names
  to delete (`expect.remove_parameters` lists the parameter names expected to
  currently exist). On `.PcbLib` `footprint` objects, the same `parameters` and
  `remove_parameters` fields read and edit footprint parameters.
- **ECO note:** Remember that `Design -> Update PCB Document` syncs component
  parameters from the schematic. When editing custom parameters on a
  project-linked board, update the matching schematic component parameter too so
  ECO does not overwrite it.

### Editing Component-Owned Primitives & 3D Bodies

You can create, update, and delete child primitives (`pad`, `track`, `arc`,
`text`, `fill`, `region`, `body_3d`) directly on any placed PCB component in one
`Ctrl+Z` Undo step:

- **Coordinate frames (`create_objects` vs `update_objects`):** When adding new
  child primitives to a new (`parent: "@ref"`) or existing
  (`parent: "<component_id>"`) component via `create_objects`, supply
  coordinates **relative to the parent component's `location`** (for `body_3d`,
  Agent Monkey also auto-rotates/flips the body to match the component's
  rotation and side). By contrast, `query_objects` and `update_objects` always
  use **board coordinates** measured from the user origin.
- **Locks & built-in texts:** `primitives_locked` reflects and toggles Altium's
  UI *"Lock Primitives"* flag without blocking API edits. Setting `locked: true`
  on a primitive or its parent component blocks edits until unlocked, and you
  can unlock in the **same** `update_objects` batch (`set: { "locked": false }`).
  Built-in component designator and comment texts cannot be deleted (toggle
  `designator_visible` / `comment_visible` on the component instead). Setting
  `hole > 0` on a `pad` requires `layer: "MULTILAYER"`.
- **3D body (`body_3d`) rules:**
  - On **`create_objects`**, provide either extruded `points` (omit `location`,
    which is refused when `points` are supplied) or an absolute `step_file`
    (`.step`/`.stp` with a valid `ISO-10303-21` header; optional `location` is
    the component-relative X/Y offset, defaulting to `(0, 0)`).
  - On **`query_objects` & `update_objects`**, `location` is the body's
    bounding-box center (`BodyCenter`); updating `location` translates either an
    extruded or STEP body so its center lands at `{ x, y }`.
  - `step_file` and `points` cannot be updated together; `points` only applies
    to extruded bodies, and `rotation_x`, `rotation_y`, `rotation_z` only apply
    to STEP/generic bodies (or when supplying `step_file` in the same change).
  - For `expect.step_file`, pass the embedded filename returned by
    `query_objects` — or `""` when converting an extruded body (whose query
    output omits `step_file`) to a STEP model.
- **Library-divergence notice:** Editing or deleting child primitives on a
  placed component adds a receipt `note` flagging that local board geometry now
  diverges from its source `.PcbLib` (and may be overwritten by *Update From PCB
  Libraries*).

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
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
        "step_file": "C:\\Models\\R0603.step",
        "location": { "x": 20.0, "y": 15.0 },
        "rotation_z": 90
      }
    }
  ]
}
```

---

## Net-Assigned Routing, Vias, Pads & Polygons

All electrical primitives (`track`, `arc`, `via`, `pad`, `fill`, `region`,
`polygon`) accept an optional `net` name. If the net does not yet exist on the
board, Agent Monkey creates it automatically and refreshes connectivity so
Altium's ratsnest updates right away.

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "units": "mm",
  "objects": [
    {
      "kind": "track",
      "layer": "TOP",
      "net": "VIN_12V",
      "start": { "x": 10, "y": 15 },
      "end": { "x": 20, "y": 15 },
      "line_width": 0.5
    },
    {
      "kind": "via",
      "net": "VIN_12V",
      "location": { "x": 20, "y": 15 },
      "diameter": 0.8,
      "hole": 0.4,
      "from_layer": "TOP",
      "to_layer": "BOTTOM",
      "tenting_top": true,
      "tenting_bottom": true
    },
    {
      "kind": "polygon",
      "layer": "BOTTOM",
      "net": "GND",
      "name": "GND_BOT",
      "remove_dead": true,
      "points": [
        { "x": 2, "y": 2 },
        { "x": 48, "y": 2 },
        { "x": 48, "y": 28 },
        { "x": 2, "y": 28 }
      ]
    }
  ]
}
```

### Repouring Polygons

After moving parts or adding traces and vias, call `repour_polygons` to rebuild
all pours (or a subset via `polygons`, matching polygon names or ids):

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "polygons": ["GND_BOT"]
}
```

---

## Routing Context & Non-Modal Routing Assist (`get_routing_context`, `route_assist`)

### Inspecting Live Routing Context (`get_routing_context`)

Before laying down or cleaning up traces, call `get_routing_context` to read
differential pairs (positive/negative lengths, signed skew `length_delta`,
absolute skew `abs_length_delta`, and matching diff-pair rule widths and gaps),
per-net routed/signal/Manhattan/estimated lengths, net classes, unrouted counts,
and enabled routing rules (`CLEARANCE`, `WIDTH`, `ROUTING_VIA_STYLE`,
`DIFFERENTIAL_PAIRS_ROUTING`, `MATCHED_LENGTHS`, `MAX_MIN_LENGTH`):

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "units": "mm",
  "diff_pairs_only": true,
  "include_rules": true
}
```

Pass `connectivity_path: { "from_id": "...", "to_id": "..." }` on Altium 26+ to
trace the shortest routed copper path between two primitives on the same net.
Pair `get_routing_context` with `get_unrouted` for airwire endpoints,
`get_layer_stack` (`include_pin_pairs: true`) for xSignal delays, and
[Design Rules, PCB Classes & DRC](verification-and-project.md) to author
classes, differential pairs, routing rules, and DRC options via
`manage_pcb_classes`, `manage_design_rules`, and `manage_drc_options`.

### Cleaning Up or Unrouting Traces (`route_assist`)

`route_assist` runs targeted, dialog-free routing cleanup on unlocked free
copper signal-layer tracks, arcs, and vias without touching pads, footprints,
polygons, keepouts, silkscreen, mechanical graphics, or locked copper:

- **`unroute`:** Removes unlocked free copper tracks, arcs, and (when
  `include_vias` is `true`, the default) vias in one `Ctrl+Z` Undo step.
- **`gloss`:** Runs Altium's built-in `PCB:Gloss` (`Track=True`) on the resolved
  tracks and arcs so they hug obstacles and smooth corners.
- **`retrace`:** Runs Altium's built-in `PCB:Retrace` (`Track=True`) on the
  resolved tracks and arcs to re-apply width and diff-pair gap rules and push
  neighbors aside.

Every call requires a target scope (`nets`, `diff_pairs`, `components`,
`object_ids`, or `use_current_selection: true` on its own), optionally narrowed
by `layers`. Preview any call first with `dry_run: true`, and check `before` /
`after` counts and routed lengths in the reply:

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "gloss",
  "units": "mm",
  "diff_pairs": ["USB_D"],
  "dry_run": false
}
```

If `gloss` or `retrace` is called with `dry_run: false` and zero unlocked copper
tracks or arcs match, Agent Monkey stops immediately with HTTP `400`
(`no_routed_tracks`) so Altium never asks you to pick a trace interactively.
Unknown net, pair, component, or object targets return `404` (`net_not_found`,
`diff_pair_not_found`, `component_not_found`, `object_not_found`), and a
read-only/locked board or active interactive Altium command returns `409`
(`board_read_only`, `interactive_process_active`, `document_not_active`).

> **Note:** `unroute` runs in one `Ctrl+Z` Undo step. `gloss` and `retrace`
> invoke Altium's own PCB commands, so Altium records its normal command Undo
> step directly. If the board has copper pours, call `repour_polygons` afterward
> to refresh clearances.

---

## Board Outline & Keepouts

- Read the current outline with `query_objects` (`kinds: ["board_outline"]`).
- Update the outline with `create_objects` (`kind: "board_outline"`,
  `points: [...]`) or `update_objects` (`id: "board_outline"`,
  `expect: { points: [...] }`, `set: { points: [...] }`).
- Draw keepouts or board cutouts with `kind: "region"`, setting `region_kind`
  (`"COPPER"`, `"BOARD_CUTOUT"`, `"POLYGON_CUTOUT"`, `"DASHED_OUTLINE"`,
  `"CAVITY_DEFINITION"`) and setting `is_keepout: true/false` separately.

---

## Layer Stackup, Controlled Impedance & Simbeor Evaluation

Agent Monkey exposes Altium Designer's **Layer Stack Manager (LSM)** and live
**Simbeor SFS 2D electromagnetic field solver** through three complementary
tools alongside `query_objects` / `update_objects` for mechanical layers:

1. **`get_layer_stack`** *(read-only)* — full physical stackup, dielectric
   subtypes (`CORE`/`PREPREG`/`SURFACE_MATERIAL`/`FILM`), solder mask `Dk`/`Df`
   and expansion, global copper surface roughness (`NONE`,
   `MODIFIED_HAMMERSTAD`, `HURAY_SNOWBALL`, `MODIFIED_GROISS`, `HEMISPHERICAL`,
   `HURAY_BRACKEN`), electrical/thermal settings (`copper_resistance`,
   `via_plating_thickness`, `ambient_temperature_c`, `temperature_rise_c`,
   `is_symmetric`, `stackup_type`), substacks, impedance profiles with Simbeor
   RLGC / even-odd / common-mode / `propagation_delay_ns_per_m` / `calc_mode`,
   drill/via pairs (including `BACKDRILL`), optional xSignal `pin_pairs`, and
   optional Altium Material Library (`include_materials: true`) and stackup
   template (`include_templates: true`) catalogs.
2. **`evaluate_impedance`** *(read-only, zero board mutation)* — invokes
   Altium's live Simbeor 2D field solver directly in memory for arbitrary
   what-if geometries without creating or editing any impedance profile on the
   board.
3. **`manage_layer_stack`** *(23 actions)* — full non-modal Layer Stack Manager
   authoring, Simbeor profile recomputation, stackup exports
   (`stackup`/`xml`/`xml_ext`/`csv`/`xlsx`/`simbeor`), stackup loading, via
   spans & backdrills, material/template catalogs, and native PNG cross-section
   and board-stackup diagram rendering (`render_diagram`).

### Inspecting the Full Stackup (`get_layer_stack`)

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "units": "mm",
  "include_impedance": true,
  "include_drill_pairs": true,
  "include_pin_pairs": true,
  "include_lsm_details": true,
  "include_materials": false,
  "include_templates": false
}
```

> **Delay units note:** Altium's raw `IPCB_TraceImpedance` API stores delay in
> `ns/inch`; `get_layer_stack` provides true Simbeor propagation delay in
> `propagation_delay_ns_per_m` (`ns/m`) alongside `ze_ohm`, `zo_ohm`,
> `z_common_ohm`, `inductance_nh_per_m`, and `capacitance_pf_per_m` (in
> addition to PCB's raw `propagation_speed`), while `evaluate_impedance`
> returns both `propagation_delay_ns_per_m` and `propagation_speed_m_per_s`.

### Live Simbeor 2D Solver (`evaluate_impedance`)

`evaluate_impedance` runs Altium's full Simbeor SFS 2D solver (`mode`:
`"forward"`, `"reverse_width"`, or `"reverse_gap"`) against **either** an open
board's live stackup (`document_path`, optionally with `sub_stack` and
`stackup_overrides`) **or** a completely standalone `custom_stackup` (no open
board required; `document_path` and `custom_stackup` are mutually exclusive —
passing both or neither fails with `invalid_input`):

- **`forward`:** Geometry (`trace_width`, optional `diff_pair_gap`,
  `clearance_to_plane`) → `z_ohm`, `z_diff_ohm`, `z_common_ohm`, `ze_ohm`,
  `zo_ohm`, `propagation_delay_ns_per_m`, `propagation_speed_m_per_s`,
  `inductance_nh_per_m`, `capacitance_pf_per_m`, and `error_percent` (when
  `target_ohm` is supplied).
- **`reverse_width`:** Target `target_ohm` (plus `diff_pair_gap > 0` when
  `is_diff_pair: true`) → solved `trace_width` and full electrical results.
- **`reverse_gap`:** Target `target_ohm` + fixed `trace_width` (with
  `is_diff_pair: true`) → solved `diff_pair_gap` and full electrical results.
- **`stackup_overrides`:** Temporarily override any layer's `thickness`,
  `dielectric_constant`, `loss_tangent`, or `frequency_ghz` (identifying layers
  by `layer_index` — preferred when dielectric names repeat — or `layer`,
  including solder-mask layers) without touching the board; combine with
  top-level or per-sweep `etch_factor`, `use_solder_mask`, and
  `solder_mask_thickness_*` overrides for fab corners (e.g., JLCPCB vs. nominal
  Altium) or +/-10% manufacturing sweeps.
- **Multi-layer / split-plane `batch_sweeps` (up to 64 points):** Each sweep
  entry can override `mode`, `trace_width`, `diff_pair_gap`,
  `clearance_to_plane`, `target_ohm`, `etch_factor`, `use_solder_mask`,
  `solder_mask_thickness_*`, `roughness`, `stackup_overrides`, **and** `layer`,
  `ref_top_layer`, `ref_bottom_layer` (pass `"NONE"` to explicitly drop an
  auto-inferred reference plane), `is_diff_pair`, and `is_coplanar`. This lets
  an agent profile an entire multi-layer routed trace segment by segment
  (including neck-downs, layer transitions, and split reference planes) in a
  single MCP call.
- **`.sls` Simbeor solution export:** Pass `export_simbeor_solution_path` to
  write a native Simbeor `.sls` project file for deeper frequency-domain S-param
  or loss modeling.

```json
{
  "mode": "forward",
  "units": "mm",
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "layer": "TOP",
  "is_diff_pair": true,
  "trace_width": 0.15,
  "diff_pair_gap": 0.127,
  "target_ohm": 90.0,
  "use_solder_mask": true,
  "solder_mask_thickness_between_traces": 0.025,
  "solder_mask_thickness_on_top_of_traces": 0.015,
  "stackup_overrides": [
    { "layer": "Top Solder", "dielectric_constant": 3.8, "loss_tangent": 0.02 }
  ],
  "export_simbeor_solution_path": "C:\\Designs\\PowerStage\\.agent_monkey\\usb90.sls",
  "batch_sweeps": [
    { "label": "neckdown_top", "trace_width": 0.12, "diff_pair_gap": 0.10 },
    { "label": "inner_mid1", "layer": "MID1", "trace_width": 0.13, "diff_pair_gap": 0.127 },
    { "label": "fab_hi_dk", "stackup_overrides": [{ "layer": "Dielectric 1", "dielectric_constant": 4.4 }] }
  ]
}
```

For quick standalone what-if calculations with no open PCB, pass
`custom_stackup` (ordered top-to-bottom):

```json
{
  "mode": "reverse_width",
  "units": "mm",
  "layer": "TOP",
  "ref_bottom_layer": "GND",
  "is_diff_pair": true,
  "diff_pair_gap": 0.15,
  "target_ohm": 100.0,
  "use_solder_mask": true,
  "custom_stackup": [
    { "kind": "solder_mask", "name": "TopMask", "thickness": 0.025, "dielectric_constant": 3.8, "loss_tangent": 0.02 },
    { "kind": "signal", "name": "TOP", "thickness": 0.035 },
    { "kind": "dielectric", "name": "PP1080", "thickness": 0.10, "dielectric_constant": 4.05, "loss_tangent": 0.015 },
    { "kind": "plane", "name": "GND", "thickness": 0.035 }
  ]
}
```

### Editing Stackups, Impedance Profiles, Exports & Cross-Section Diagrams (`manage_layer_stack`)

`manage_layer_stack` exposes 23 non-modal Layer Stack Manager actions on any
open `.PcbDoc` (`list_materials` and `list_templates` also work without a
`document_path`; all mutations support `dry_run: true`, validate up front, and
never auto-save):

| Category | Actions |
| --- | --- |
| **Diagrams & Catalogs (read-only)** | `render_diagram` (`transmission_line` or `board_stackup` PNG — returns a native MCP `image/png` content block when `include_base64: true` [default] and optionally saves to `output_path`), `list_materials`, `list_templates`, `export_stackup` (`stackup`, `xml`, `xml_ext`, `csv`, `xlsx`, `simbeor`) |
| **Impedance Profiles & Solving** | `create_impedance_profile`, `update_impedance_profile`, `delete_impedance_profile`, `update_trace_impedance`, `compute_impedance` |
| **Layers, Substacks & Settings** | `update_stackup_settings` (`roughness`, `copper_resistance`, `via_plating_thickness`, `ambient_temperature_c`, `temperature_rise_c`, `make_symmetric`), `load_stackup` (local XML `.stackup`/`.xml` via `file_path` or Altium 365 workspace stackup template via `template_hrid`/`item_revision_guid` — binary OLE files fail fast with HTTP `400`), `add_layer`, `update_layer`, `move_layer`, `delete_layer`, `add_substack`, `update_substack`, `delete_substack` |
| **Via Spans, Backdrills & Pin Pairs** | `create_via_span`, `update_via_span`, `delete_via_span` (`THRU`, `BLIND`, `BURIED`, `STACKED_MICROVIA`, `SKIP_MICROVIA`, `BACKDRILL`), `create_pin_pair`, `delete_pin_pair` |

Example: create a 90 Ω differential impedance profile (which runs Simbeor
automatically on creation) and render its `TOP`-layer transmission-line
cross-section PNG:

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "create_impedance_profile",
  "units": "mm",
  "name": "USB_90",
  "profile_type": "DIFFERENTIAL",
  "target_ohm": 90.0,
  "tolerance_percent": 10.0
}
```

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "render_diagram",
  "diagram_kind": "transmission_line",
  "profile": "USB_90",
  "layer": "TOP",
  "width": 640,
  "height": 420
}
```

> **Undo note:** Altium's Layer Stack Manager applies stackup, profile, and via
> span commits directly to the board outside `PCB:Undo`. Preview edits with
> `dry_run: true`, export a backup first with
> `action: "export_stackup"` (`export_format: "stackup"`), or close without
> saving to discard.

### Mechanical Layers & Mirror Pairs (`query_objects` / `update_objects`)

`query_objects` with `kinds: ["layer"]` returns every copper layer in stack
order alongside mechanical and standard layers. Use `update_objects` for quick
mechanical-layer enable/rename/mirror-pair updates (`mechanical_pair`, `""`
unpairs):

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "units": "mil",
  "changes": [
    {
      "id": "MECHANICAL36",
      "expect": { "enabled": false, "name": "Mechanical 36", "mechanical_pair": "" },
      "set": { "enabled": true, "name": "Virtual Pin 1 Top", "mechanical_pair": "MECHANICAL37" }
    }
  ]
}
```
