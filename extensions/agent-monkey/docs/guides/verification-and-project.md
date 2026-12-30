# ECO, Design Rules, PCB Classes, DRC, Ratsnest & Project Metadata

Agent Monkey lets agents synchronize schematics to boards headlessly
(`update_pcb`), link PCB component UniqueIDs (`link_components`), run
Schematic-to-PCB ECO diffs (`compare_sch_pcb`), inspect and edit PCB design
rules, manage PCB object classes and differential pairs, configure Online and
Batch DRC options, run Altium's batch DRC without modal popups (with optional
deferral when Altium is on an inactive virtual desktop), check unrouted
ratsnest airwires, and manage project parameters, assembly variants, and Altium
preferences.

---

## Project & Document Lifecycle (`open_document`, `close_documents`, `remove_document`, `close_project`, `compile_project`, `save_documents`, `focus_project`)

Agent Monkey covers the full non-modal project and document lifecycle without
ever triggering Altium's *"Save changes?"* modal popups:

- **Session & dirty-state visibility:**
  - `get_session` reports `workspace_path`, `free_document_count`, and
    `free_document_paths` (open standalone Free Documents not owned by any open
    project).
  - `list_projects` reports `is_modified`, `needs_compile`,
    `open_document_count`, and `modified_document_count` on every open project.
  - `list_project_documents` reports `project_modified` alongside each
    document's `is_open` and `state` (`"saved" | "modified" | "unknown"`).
- **Safe project focusing (`focus_project`):** Pass `open_document: false` to
  switch Altium's active project without opening any editor tab. Even with
  `open_document: true` (the default), empty 0-document projects or projects
  containing only `.IntLib` / closed `.MbaDoc` files fall back cleanly to
  setting the current workspace project (`focused_document_path: ""`) instead of
  failing.
- **Opening documents (`open_document`):** Opens an existing design document on
  disk (or activates an already-open tab) with `focus: true` (default) or in the
  background (`focus: false`). Always refuses `.IntLib` (`400
  unsupported_document_kind`) and refuses closed `.MbaDoc` 3D assemblies (`409
  mba_not_open`) unless `allow_multiboard_assembly: true`.
- **Closing documents (`close_documents`):** Closes open tabs by
  `document_paths`, all open child documents of `project_path` (keeping the
  project open), and/or `all_free_documents: true`. Project files (`.PrjPcb`,
  `.PrjMbd`) must be closed with `close_project`.
- **Closing projects (`close_project`):** Closes one open project
  (`project_path`) or every open project (`all: true`) along with owned
  sub-projects and non-shared open child tabs. Pre-checks compilation state,
  closability, and unsaved edits before mutating anything.
- **Explicit dirty-state policy (`unsaved_changes`):** `close_project`,
  `close_documents`, and `remove_document` all default to
  `unsaved_changes: "refuse"` (returning `409 unsaved_documents` listing every
  modified path). Pass `unsaved_changes: "save"` to save dirty files first
  (aborting before closing if any save fails) or `unsaved_changes: "discard"`
  to clear modified flags and close without saving or popping prompts. All three
  support `dry_run: true`.
- **Detaching documents (`remove_document`):** Detaches a source document from
  an open project without deleting the file on disk (`file_deleted_on_disk` is
  always `false`). By default (`close_if_open: true`), closes the open editor
  tab **before** detaching so the document never leaks into Free Documents.
- **Bulk saving (`save_documents`):** Save explicit `document_paths`, an entire
  `project_path`, or pass `all_open: true` to save every modified open project,
  child document, and Free Document in one call (supports `dry_run: true`).
- **Headless compilation (`compile_project`):** Compiles an open single-board
  `.PrjPcb` headlessly without popping the Messages panel (`force: true` by
  default for a full recompile; `force: false` for smart incremental compile),
  returning hierarchy/component/net counts and capped `violations[]`.

Example `close_project` input saving any modified files before closing:

```json
{
  "project_path": "C:\\Designs\\PowerStage\\PowerStage.PrjPcb",
  "unsaved_changes": "save",
  "dry_run": false
}
```

---

## Headless Schematic-to-PCB ECO & Component Linking (`update_pcb`, `link_components`, `compare_sch_pcb`)

### Non-Modal Schematic-to-PCB ECO Diff (`compare_sch_pcb`)

`compare_sch_pcb` compiles the live schematic and compares it against the open
`.PcbDoc` without opening Altium's modal ECO dialog. It reports:

- Missing or extra components on the PCB (`missing_on_pcb`, `extra_on_pcb`).
- Footprint, comment, and broken `SourceUniqueId` mismatches.
- **`unlinked_on_pcb`:** PCB components whose designator matches a compiled
  schematic component but whose `SourceUniqueId` link is blank (for example,
  parts created manually on a board or imported before linking). Whenever
  `unlinked_on_pcb` is non-empty, `is_in_sync` is `false` and the interactive
  `open_report: true` HTML report displays the unlinked parts rather than
  reporting `"IN SYNC"`.
- Missing/extra nets and pin-to-pad net mismatches (`pin_net_diffs`).

### Headless Schematic-to-PCB ECO (`update_pcb`)

`update_pcb` drives Altium's native WorkspaceManager comparison, difference,
and change pipeline completely headlessly (**zero modal dialogs**) on **Altium
Designer 25 and later** (AD 24.10 returns `501 unsupported_altium_version`,
directing callers to `link_components` + `create_objects` + `compare_sch_pcb`):

- **Preview first (`dry_run: true`):** Compiles the schematic and PCB logical
  document, generates all ECO differences and modifications, applies filters,
  and validates every enabled modification via Altium's ECO validator without
  mutating the board.
- **Selective filtering:** Rooms are excluded by default (`include_rooms: false`)
  and specific canonical modification kinds can be skipped with
  `exclude_modification_kinds` (closed `EcoModificationKind` enum — unknown
  tokens fail fast with `400 invalid_input`).
- **Safety guardrails:**
  - Single-board `.PrjPcb` projects only (`.PrjMbd` is refused).
  - Never auto-saves: `.PrjPcb`, all `.SchDoc` files, and the target `.PcbDoc`
    must exist on disk so Altium's WorkspaceManager storage checks succeed;
    brand-new in-memory documents fail fast with `409 unsaved_document` listing
    every path to save via `save_documents` first.
  - Unannotated `?` designators (including multi-part `U?A`, excluding
    graphical/non-PCB components) are refused with `409 unannotated_components`
    unless `allow_unannotated: true`.
  - `auto_link_by_designator: true` cannot be combined with `dry_run: true`
    (`400 invalid_input` — run `link_components(dry_run: true)` first so a dry
    run never mutates board UniqueIDs).
  - Leaves the modified `.PcbDoc` unsaved in memory (`document_modified: true`),
    preserving your active document view and active project variant.

```json
{
  "project_path": "C:\\Designs\\PowerStage\\PowerStage.PrjPcb",
  "dry_run": true,
  "include_rooms": false
}
```

### Headless Component Linking (`link_components`)

`link_components` links compiled schematic components to existing live PCB
components across **all supported Altium versions (AD 24.10–26.12)** without
opening Altium's modal Component Links dialog. In a single `Ctrl+Z` Undo step
(skipped on `dry_run: true`), it populates Altium's full ECO link metadata
(`SourceDesignator`, `SourceUniqueId`, `SourceHierarchicalPath`,
`ChannelOffset`, `SourceCompDesignItemID`, `SourceDescription`, and
`SourceComponentLibrary`):

- **Deterministic priority:** Explicit overrides (`explicit_links`, each naming
  `pcb_id` plus `sch_unique_id` and/or `designator`), then valid existing links,
  then unambiguous case-insensitive physical designator matches
  (`match_by_designator: true`, default).
- **Safe defaults:** Existing non-empty `SourceUniqueId` links are preserved
  unless `overwrite_existing_links: true`. Duplicate targets, conflicting
  `explicit_links`, or `match_by_designator: false` without `explicit_links`
  are refused with `400 invalid_input` before mutating anything; ambiguous
  designators are reported in `ambiguous[]` and left untouched.

```json
{
  "project_path": "C:\\Designs\\PowerStage\\PowerStage.PrjPcb",
  "dry_run": true,
  "match_by_designator": true,
  "overwrite_existing_links": false
}
```

### Brand-New Project Schematic-to-PCB Workflow

When creating a project from scratch, run this sequence so every document is
registered on disk before ECO compilation and verified afterward:

1. `create_project` — create the `.PrjPcb`.
2. `create_document` — create the `.SchDoc` (`kind: "sheet"`) and `.PcbDoc`
   (`kind: "board"`).
3. `create_objects` — add schematic components (with footprints), wires, and
   net labels (and run `annotate_schematics` if any `?` designators remain).
4. `save_documents` — write the new `.PrjPcb`, `.SchDoc`, and `.PcbDoc` to disk
   once so WorkspaceManager ECO can resolve them.
5. `update_pcb` (`dry_run: true`) — preview and validate the generated ECO
   modifications.
6. `update_pcb` (`dry_run: false`) — execute the validated ECO headlessly into
   the open PCB in memory.
7. `compare_sch_pcb` — confirm `is_in_sync: true`, zero diffs, and empty
   `unlinked_on_pcb`.

---

## Managing PCB Design Rules (`manage_design_rules`)

`manage_design_rules` supports seven actions on any open `.PcbDoc`: `"list"`,
`"create"`, `"update"`, `"delete"`, `"reorder"`, `"export_rul"`, and
`"import_rul"`. Every mutation validates rule kinds, scope queries
(`CheckExpression`), typed `settings`, coordinate ranges, and ordered
min/preferred/max bounds up front before changing anything, supports
`dry_run: true`, and never auto-saves the board.

> **Undo note:** Altium's `PCB:Undo` reverts geometric primitives, **not**
> `IPCB_Rule` changes. Preview complex edits with `dry_run: true`, snapshot the
> board's rules with `action: "export_rul"` before bulk edits, or close without
> saving to discard.

### List Active Rules

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "list",
  "units": "mil",
  "rule_kinds": ["CLEARANCE", "WIDTH", "ROUTING_VIA_STYLE", "DIFFERENTIAL_PAIRS_ROUTING"],
  "enabled_only": true,
  "include_raw_parameters": false
}
```

### Create or Update Rules (Priorities, Per-Layer & Matrices)

#### Per-layer `WIDTH` rule with priority

Top-level `min_width` / `preferred_width` / `max_width` apply across all copper
layers first, then `layer_values[]` overrides individual layers:

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "create",
  "units": "mil",
  "rule": {
    "name": "Power_12V_Width",
    "rule_kind": "WIDTH",
    "scope1": "InNetClass('PWR_12V')",
    "priority": 1,
    "min_width": 20,
    "preferred_width": 35,
    "max_width": 80,
    "layer_values": [
      { "layer": "TOP", "min_width": 20, "preferred_width": 35, "max_width": 80 },
      { "layer": "BOTTOM", "min_width": 15, "preferred_width": 25, "max_width": 60 }
    ],
    "enabled": true,
    "drc_enabled": true
  }
}
```

#### `CLEARANCE` rule with sparse `clearance_matrix`

Setting `clearance_matrix` automatically enables `settings.is_matrix = true`. On
readback, `clearance_matrix` emits only cells that differ from scalar
`clearance`:

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "create",
  "units": "mil",
  "rule": {
    "name": "HV_Clearance",
    "rule_kind": "CLEARANCE",
    "scope1": "InNetClass('HV_48V')",
    "scope2": "All",
    "net_scope": "DIFFERENT_NETS_ONLY",
    "layer_kind": "SAME_LAYER",
    "priority": 1,
    "clearance": 12,
    "clearance_matrix": [
      { "object1": "TRACK", "object2": "POLY", "clearance": 16 },
      { "object1": "SMD_PAD", "object2": "VIA", "clearance": 14 }
    ]
  }
}
```

#### `DIFFERENTIAL_PAIRS_ROUTING` & `ROUTING_VIA_STYLE`

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "create",
  "units": "mil",
  "rule": {
    "name": "USB_90Ohm_Diff",
    "rule_kind": "DIFFERENTIAL_PAIRS_ROUTING",
    "scope1": "InDifferentialPairClass('USB_HS')",
    "priority": 1,
    "min_width": 4.5,
    "preferred_width": 5.0,
    "max_width": 5.5,
    "min_gap": 4.5,
    "preferred_gap": 5.0,
    "max_gap": 5.5,
    "layer_values": [
      { "layer": "TOP", "min_width": 5.0, "preferred_width": 5.5, "max_width": 6.0, "min_gap": 4.5, "preferred_gap": 5.0, "max_gap": 5.5 }
    ],
    "settings": { "max_uncoupled_length": 250, "impedance_driven": false }
  }
}
```

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "create",
  "units": "mil",
  "rule": {
    "name": "BGA_Signal_Via",
    "rule_kind": "ROUTING_VIA_STYLE",
    "scope1": "InNetClass('BGA_ESCAPE')",
    "priority": 1,
    "min_hole": 8,
    "preferred_hole": 10,
    "max_hole": 12,
    "min_diameter": 16,
    "preferred_diameter": 18,
    "max_diameter": 22,
    "settings": { "via_style": "THRU_HOLE" }
  }
}
```

#### Typed `settings` (`POLYGON_CONNECT_STYLE`, `SOLDER_MASK_EXPANSION`, `MATCHED_LENGTHS`, DFM)

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "create",
  "units": "mil",
  "rule": {
    "name": "GND_Direct_Via_Connect",
    "rule_kind": "POLYGON_CONNECT_STYLE",
    "scope1": "InNet('GND')",
    "priority": 1,
    "settings": {
      "connect_style": "RELIEF",
      "relief_air_gap": 10,
      "relief_conductor_width": 12,
      "relief_entries": 4,
      "relief_angle": "45",
      "via_connect_style": "DIRECT"
    }
  }
}
```

#### Renaming & Reordering Rules

- **Update / rename:** Pass `target` (old rule name or `id`) with `rule.name` set to the new name, or pass `rule.id` + `rule.name`. Changing `rule.rule_kind` on an existing rule is refused; delete and recreate instead.
- **Reorder (`action: "reorder"`):** Assigns contiguous 1-based priorities within `rule_kind`. Rules of `rule_kind` omitted from `rule_order` stay appended in their existing relative order:

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "reorder",
  "rule_kind": "CLEARANCE",
  "rule_order": ["HV_Clearance", "DiffPair_Clearance", "Clearance"]
}
```

#### Bulk Rule Bundles (`export_rul` / `import_rul`)

`export_rul` and `import_rul` read and write **Agent Monkey's modal-free UTF-8
`|KEY=VALUE|` rule bundle format** (serialized via Altium's
`Export_ToParameters` / `Import_FromParameters` — **not** Altium's GUI binary
OLE `.RUL` format, which pops a blocking modal dialog and is rejected cleanly
if passed to `import_rul`).

- `export_rul` returns `rules: []` with `file_path` and the exported rule count
  in `notes[]`.
- `import_rul` **upserts by `(name, rule_kind)`** (updating matching rules in
  place, creating missing rules, leaving unlisted existing rules intact, and
  merging imported priorities without clobbering untouched rules), and returns
  the refreshed board rule list (or `rules: []` on `dry_run: true`).

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "export_rul",
  "file_path": "C:\\Designs\\PowerStage\\rules_backup.rul"
}
```

#### Universal `raw_parameters` Escape Hatch

Of Altium's 69 `TRuleKind`s, **56 have typed codecs** and the remaining **13**
automatically emit `raw_parameters` even when `include_raw_parameters: false`.
Call `action: "list"` with `include_raw_parameters: true` to inspect exact
Altium `|KEY=VALUE|` keys on any live board. On write, `raw_parameters` is
merged *before* explicit typed fields so explicit typed fields take precedence;
protected identity keys (`UNIQUEID`, `SELECTION`, `RECORD`, `INDEXFORSAVE`,
`RULEKIND`) are refused.

### Quick Reference: Common Fields & Typed `settings` Keys

- **Common rule fields:** `name`, `rule_kind`, `scope1`, `scope2`, `priority`
  (`1..65535`), `enabled`, `drc_enabled`, `comment`, `net_scope`
  (`DIFFERENT_NETS_ONLY`, `SAME_NET_ONLY`, `ANY_NET`,
  `DIFFERENT_DIFF_PAIRS_ONLY`, `SAME_DIFF_PAIR_ONLY`), `layer_kind`
  (`SAME_LAYER`, `ADJACENT_LAYER`).
- **Top-level shorthands:** `clearance` (`CLEARANCE`, `POWER_PLANE_CLEARANCE`,
  `BOARD_OUTLINE_CLEARANCE`, `HOLE_TO_HOLE_CLEARANCE`,
  `SILK_TO_SOLDER_MASK_CLEARANCE`, `SILK_TO_SILK_CLEARANCE`,
  `Z_AXIS_CLEARANCE`), `min/preferred/max_width` (`WIDTH`,
  `DIFFERENTIAL_PAIRS_ROUTING`), `min/preferred/max_gap`
  (`DIFFERENTIAL_PAIRS_ROUTING`), `min/preferred/max_hole` (`ROUTING_VIA_STYLE`;
  `min_hole`/`max_hole` also on `MAX_MIN_HOLE_SIZE`),
  `min/preferred/max_diameter` (`ROUTING_VIA_STYLE`), `layer_values[]`,
  `clearance_matrix[]` (15 tokens: `ARC`, `TRACK`, `SMD_PAD`, `TH_PAD`, `VIA`,
  `FILL`, `POLY`, `REGION`, `TEXT`, `HOLE`, `OUTLINE_EDGE`, `CAVITY_EDGE`,
  `CUTOUT_EDGE`, `SPLIT_BARRIER`, `SPLIT_CONTINUATION`), and `routing_layers`
  (`{ "TOP": true, "BOTTOM": true }`).

| Rule Kind(s) | Typed `settings` Keys |
| --- | --- |
| `CLEARANCE` | `ignore_pad_to_pad`, `is_matrix` |
| `WIDTH` / `DIFFERENTIAL_PAIRS_ROUTING` | `impedance_driven`, `impedance_profile_id` (from `get_layer_stack` or `manage_layer_stack` `create_impedance_profile`; see [Layer Stackup & Simbeor](pcb-editing.md#layer-stackup-controlled-impedance-simbeor-evaluation)), `min_impedance`, `preferred_impedance`, `max_impedance`; `WIDTH`: `check_connected_copper`; `DIFFERENTIAL_PAIRS_ROUTING`: `max_uncoupled_length` |
| `ROUTING_VIA_STYLE` | `via_style` (`THRU_HOLE`, `BLIND_BURIED_PAIR`, `BLIND_BURIED_ANY`, `NONE`), `use_via_templates` (read-only: `via_templates`) |
| `ROUTING_CORNER_STYLE` / `ROUTING_TOPOLOGY` / `ROUTING_PRIORITY` | `style` (`90`, `45`, `ROUND`), `min_setback`, `max_setback`; `topology` (`SHORTEST`, `HORIZONTAL`, `VERTICAL`, `DAISY_CHAIN_SIMPLE`, `DAISY_CHAIN_MID_DRIVEN`, `DAISY_CHAIN_BALANCED`, `STARBURST`); `routing_priority` |
| `POLYGON_CONNECT_STYLE` | `connect_style` (`RELIEF`, `DIRECT`, `NO_CONNECT`), `relief_air_gap`, `relief_conductor_width`, `relief_entries`, `relief_angle` (`0`, `45`, `90`, `135`), `conductor_by_pad_edge`, `enable_min_distance`, `min_distance`, `same_pad_and_via_params`; per-type prefixes `th_pad_`, `smd_pad_`, `via_` + `connect_style` / `relief_air_gap` / `relief_conductor_width` / `relief_entries` / `relief_angle` |
| `POWER_PLANE_CONNECT_STYLE` | `connect_style`, `relief_air_gap`, `relief_conductor_width`, `relief_entries`, `relief_expansion` (signed), `same_pad_and_via_params`; per-type prefixes `pad_`, `via_` + `connect_style` / `relief_air_gap` / `relief_conductor_width` / `relief_entries` / `relief_expansion` (signed) |
| `SOLDER_MASK_EXPANSION` / `PASTE_MASK_EXPANSION` | `SOLDER_MASK_EXPANSION`: `expansion` (signed), `expansion_bottom` (signed), `use_separate_expansions`, `from_hole_edge`, `tenting_top`, `tenting_bottom`; `PASTE_MASK_EXPANSION`: `expansion` (signed), `percent` (signed), `use_percent`, `use_paste`, `th_pad_use_top_paste`, `th_pad_use_bottom_paste` |
| `MAX_MIN_HOLE_SIZE` / `MINIMUM_ANNULAR_RING` / `MINIMUM_SOLDER_MASK_SLIVER` / `ACUTE_ANGLE` | `MAX_MIN_HOLE_SIZE`: `min_hole`, `max_hole`, `absolute_values`, `min_percent`, `max_percent`; `MINIMUM_ANNULAR_RING`: `min_annular_ring`; `MINIMUM_SOLDER_MASK_SLIVER`: `min_solder_mask_sliver`; `ACUTE_ANGLE`: `min_angle`, `check_tracks_only` |
| `HOLE_TO_HOLE_CLEARANCE` / `SILK_TO_SOLDER_MASK_CLEARANCE` / `CREEPAGE` / `BACK_DRILLING` / `LAYER_PAIR` | `HOLE_TO_HOLE_CLEARANCE`: `clearance`, `allow_stacked_micro_vias`; `SILK_TO_SOLDER_MASK_CLEARANCE`: `clearance`, `clearance_to_exposed_copper`; `CREEPAGE`: `check_distance`, `apply_to_polygon_pour`, `ignore_internal_layers`; `BACK_DRILLING`: `max_stub_length`, `oversize`, `oversize_pos_tol`, `oversize_neg_tol`, `use_top_layer`, `use_bottom_layer`; `LAYER_PAIR`: `enforce_layer_pairs` |
| `MATCHED_LENGTHS` / `MAX_MIN_LENGTH` / `RETURN_PATH` / `PARALLEL_SEGMENT` / `DAISY_CHAIN_STUB_LENGTH` / `MAX_MIN_IMPEDANCE` | `MATCHED_LENGTHS`: `tolerance`, `delay_tolerance`, `use_delay_units`, `amplitude`, `gap`, `style` (`90`, `45`, `ROUND`, `MITERED_90`), `phase_matching`, `phase_tolerance`, `phase_delay_tolerance`, `phase_distance`, `target_source_name`, `check_nets_in_diff_pair`, `check_diff_pair_vs_diff_pair`, `check_between_xsignals`, `check_other_electrical_objects`; `MAX_MIN_LENGTH`: `min_length`, `max_length`, `min_delay`, `max_delay`, `use_delay_units`; `RETURN_PATH`: `gap_limit`, `impedance_profile_id`, `max_stitch_via_distance`, `max_stitch_via_distance_enabled`, `use_anti_pads`, `reference_net` (Altium 26.12+), `reference_net_kind` (`NET`/`NET_CLASS`, Altium 26.12+); `PARALLEL_SEGMENT`: `gap`, `limit`; `DAISY_CHAIN_STUB_LENGTH`: `limit`; `MAX_MIN_IMPEDANCE`: `min_impedance`, `max_impedance` |
| `SHORT_CIRCUIT` / `VIAS_UNDER_SMD` / `BROKEN_NETS` / `NET_ANTENNAE` / `MODIFIED_POLYGON` / `MAXIMUM_VIA_COUNT` | `SHORT_CIRCUIT` & `VIAS_UNDER_SMD`: `allowed`; `BROKEN_NETS`: `check_bad_connections`, `highlight_polygons`; `NET_ANTENNAE`: `tolerance`; `MODIFIED_POLYGON`: `allow_modified`, `allow_shelved`; `MAXIMUM_VIA_COUNT`: `limit` |
| `SMD_NECK_DOWN` / `SMD_PAD_ENTRY` / `SMD_TO_CORNER` / `SMD_TO_PLANE` | `SMD_NECK_DOWN`: `percent`; `SMD_PAD_ENTRY`: `can_side`, `can_corner`, `can_any_angle`, `can_ignore_first_corner`; `SMD_TO_CORNER` & `SMD_TO_PLANE`: `distance` |
| `COMPONENT_CLEARANCE` / `MAX_MIN_HEIGHT` / `COMPONENT_ROTATIONS` / `FANOUT_CONTROL` | `gap`, `vertical_gap`, `horizontal_gap` (Altium 26.1+), `collision_check_mode` (`QUICK`, `MULTI_LAYER`, `FULL`, `COMPONENT_BODY`), `check_component_boundary`, `do_not_check_without_3d_body`, `show_distances`; `min_height`, `preferred_height`, `max_height`; `allowed_rotations`; `fanout_style` (`AUTO`, `ROWS`, `STAGGERED`, `BGA`, `UNDER_PADS`), `fanout_direction` (`NONE`, `IN_ONLY`, `OUT_ONLY`, `IN_THEN_OUT`, `OUT_THEN_IN`, `ALTERNATING`), `bga_fanout_direction` (`OUT`, `NE`, `SE`, `SW`, `NW`, `IN`), `bga_fanout_via_mode` (`CLOSEST`, `CENTERED`), `via_grid` |
| Signal Integrity (`SUPPLY_NETS`, `FLIGHT_TIME_*`, `MAX_SLOPE_*`, `SIGNAL_TOP/BASE_VALUE`, `OVERSHOOT_*`, `UNDERSHOOT_*`) | `voltage`, `max_flight_time`, `max_slope`, `minimum`, `maximum` |

---

## Managing PCB Classes & Differential Pairs (`manage_pcb_classes`)

`manage_pcb_classes` provides full CRUD for all 13 PCB object class member
kinds (`NET`, `COMPONENT`, `DIFFERENTIAL_PAIR`, `PAD`, `LAYER`, `POLYGON`,
`FROM_TO`, `DESIGN_CHANNEL`, `SPLIT_PLANE`, `OBJECT_CLASS`, `SIGNAL`, `XNET`,
`XNET_CLASS`) and PCB Differential Pair definitions (`create_diff_pair`,
`update_diff_pair`, `delete_diff_pair`), with `dry_run: true` and never
auto-saving the board:

- **Updating class members:** Pass `members` to replace the full membership
  list, `add_members` to add incrementally, `remove_members` to remove specific
  members (including layer display-name aliases on `LAYER` classes), and
  `new_name` to rename while identifying the class by `id`, `target`, or
  `name`.
- **Disambiguating same-named classes:** Pass `pcb_class: { "member_kind": "..." }`
  on `update_class` or `delete_class` when multiple class kinds share a name.
  Built-in super-classes (`super_class: true`) cannot be modified or deleted.
- **Differential pairs:** `positive_net` and `negative_net` must be distinct
  existing nets on the board not already claimed by another differential pair.

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "create_class",
  "pcb_class": {
    "name": "PWR_12V",
    "member_kind": "NET",
    "members": ["VIN_12V", "SW_NODE"]
  }
}
```

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "update_class",
  "target": "PWR_12V",
  "pcb_class": {
    "member_kind": "NET",
    "add_members": ["VOUT_5V"],
    "remove_members": ["SW_NODE"]
  }
}
```

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "create_diff_pair",
  "diff_pair": {
    "name": "USB_D",
    "positive_net": "USB_DP",
    "negative_net": "USB_DN"
  }
}
```

---

## Online & Batch DRC Options (`manage_drc_options`)

`manage_drc_options` (`action: "get"` or `"update"`) reads and updates which
rule kinds are enabled for **Online DRC** (`online_rules`,
`enable_online_rules`, `disable_online_rules`) vs. **Batch DRC**
(`batch_rules`, `enable_batch_rules`, `disable_batch_rules`), along with
`max_violation_count`, `verify_shorting_copper`, `internal_plane_warnings`,
`do_sub_net_details`, and `include_pcb_health` (read-only output also reports
`make_drc_file` and `make_drc_error_list`). Patch order applies full replacement
(`batch_rules` / `online_rules`) first, then `enable_*` (union), then
`disable_*` (subtract). DRC options are outside Altium's `PCB:Undo`; call
`action: "get"` first or preview with `dry_run: true`.

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "action": "update",
  "enable_batch_rules": ["CLEARANCE", "WIDTH", "HOLE_TO_HOLE_CLEARANCE"],
  "disable_online_rules": ["MINIMUM_SOLDER_MASK_SLIVER"],
  "max_violation_count": 500,
  "verify_shorting_copper": true
}
```

---

## Non-Modal Rule-Scoped DRC (`run_drc`)

`run_drc` runs Altium's Design Rule Check directly in memory — with **no temp
report files**, no report tabs, and no modal dialogs. When you pass
`rule_kinds` (for example `["CLEARANCE", "WIDTH", "BROKEN_NETS"]` — alias
`UNROUTED_NET` is also accepted), Altium evaluates only those rule kinds so
check-and-fix loops stay fast.

> **Hidden virtual desktops:** When Altium is on an inactive Windows virtual
> desktop at the start of `run_drc`, Agent Monkey automatically installs a
> narrow UI-thread guard that re-owns and DWM-cloaks Altium's native
> non-activating DRC Heads-Up progress overlays
> (`TForm_HeadsUpInfoTranslucent` / `TForm_HeadsUpStatusTransparent`) for the
> duration of the check so they do not bleed onto your active desktop (modal
> dialogs and all other window classes are never touched, and if you switch
> onto Altium's desktop mid-check the overlays are uncloaked). If you still
> prefer to skip heavy DRC passes altogether while Altium is hidden, pass
> `"defer_if_hidden_desktop": true` to refuse with `drc_deferred_hidden_desktop`
> (HTTP 409) until you switch to Altium's desktop or call `run_drc` with
> `defer_if_hidden_desktop: false` (the default) before sign-off. `get_session`
> also reports `on_current_virtual_desktop` when available.

By default (`validate_nets: true`), it refreshes board connectivity before
checking connectivity rules (`BROKEN_NETS`, `SHORT_CIRCUIT`, `CLEARANCE`) and
returns structured violations with coordinates, rule names, and all involved
object IDs — ready to pass straight to `show_objects` or `open_report`:

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "units": "mm",
  "rule_kinds": ["CLEARANCE", "BROKEN_NETS"],
  "validate_nets": true,
  "include_waived": false,
  "defer_if_hidden_desktop": false,
  "limit": 100
}
```

## Schematic ERC & Compilation (`review_live_design`)

`review_live_design` compiles the open project in memory (including unsaved
edits, with zero modal dialogs) and returns Altium's ERC violations:

- Pass `force_compile: true` to force a full recompile without popping the
  Messages panel.
- Pass `include_muted_checks: true` to include `muted_checks` (ERC error kinds
  set to *No Report* in project options) so agents know when a check is
  silenced.

---

## Unrouted Ratsnest Airwires (`get_unrouted`)

`get_unrouted` refreshes board connectivity and returns every remaining
unrouted ratsnest connection, optionally filtered by `nets`. Pair it with
`get_routing_context` for differential-pair skew, per-net routed/Manhattan
lengths, net classes, and active routing rules:

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "units": "mm",
  "nets": ["VIN_12V", "SW_NODE"]
}
```

---

## Project Parameters (`manage_project_parameters`)

Read, set, or remove project-level parameters on an open `.PrjPcb` (such as
`ProjectRevision`, `DrawnBy`, `AssemblyNumber`, or `SheetTotal`):

```json
{
  "project_path": "C:\\Designs\\PowerStage\\PowerStage.PrjPcb",
  "action": "set",
  "parameters": [
    { "name": "ProjectRevision", "value": "B2" },
    { "name": "DesignStage", "value": "EVT" }
  ]
}
```

---

## Project Assembly Variants (`manage_project_variants`)

Use `manage_project_variants` to edit assembly variants directly on an open
`.PrjPcb`:

- **Actions:** `"list"`, `"create_variant"`, `"delete_variant"`,
  `"set_component"`, and `"clear_component"`.
- **Component states:** Mark parts **DNP (`NOT_FITTED`)**, **fitted
  (`FITTED`)**, or **alternate (`ALTERNATE`)**.
- **Variant parameter overrides:** Add or update per-component overrides with
  `parameters`, and remove individual overrides with `remove_parameters`.
- **Clean Altium persistence:** Agent Monkey links each component variation to
  its compiled schematic `UniqueId` as well as its physical designator, so
  Altium's Variant Manager, BOM, and `save_documents` preserve it cleanly.

```json
{
  "project_path": "C:\\Designs\\PowerStage\\PowerStage.PrjPcb",
  "action": "set_component",
  "variant_name": "NO_DEBUG_HDR",
  "designator": "J4",
  "variation_kind": "NOT_FITTED",
  "parameters": [{ "name": "Comment", "value": "DNP" }],
  "remove_parameters": ["OldNote"]
}
```

---

## ActiveBOM Supply-Chain Health & A365 Project Releases (`manage_activebom`, `manage_a365_releases`)

- **`manage_activebom`:** Use `action: "get_health"` to audit an open project's
  ActiveBOM (`.BomDoc`) for missing supplier solutions, lifecycle risks
  (`Obsolete`, `NRND`, `EOL`, `Discontinued`, `LTB`), and out-of-stock parts.
  Use `add_alternate`, `add_custom_row`, `update_item`, and `delete_item` (with
  `dry_run: true` preview support) to update an open `.BomDoc` catalog
  non-modally without auto-saving.
- **`manage_a365_releases`** *(read-only)*: Use `action: "list_releases"` to
  inspect released A365 project packages (source, fabrication, assembly) and
  `action: "get_release_readiness"` to check `release_running`, release
  configurations, unsaved `dirty_documents`, and the computed `next_revision`.
  See [Altium 365 & Cloud Workspace](a365.md) for full A365 details.

```json
{
  "project_path": "C:\\Designs\\PowerStage\\PowerStage.PrjPcb",
  "action": "get_health",
  "limit": 100
}
```

---

## Optional Companion CLI: `x3 drc`, `x3 timing` & `x3 impedance`

Agent Monkey automatically probes for the optional **`x3`** offline PCB CLI on
a background thread (zero UI-thread overhead) and reports its status in
`get_session.companion_tools.x3` (`available`, `path`, `version`):

- **Fast headless DRC & timing:** When `companion_tools.x3.available` is `true`,
  agents can run `x3 drc <board.PcbDoc> --rules ... --json` (adding
  `--velocity-source field-solver` for 2D field-solver trace velocity on
  `Length`/`MatchedLengths`) and `x3 timing <board.PcbDoc> --json` for net and
  differential-pair delay/skew reports.
- **Sign-Off & Tapeout Guidance:** `x3 drc` is a high-speed offline, routing,
  and CI companion covering 15 built-in rule families (other enabled board
  rules are listed in `coverage.unsupported_rule_kinds`). **Always run Altium
  Designer's built-in Design Rule Checker (via `run_drc` or Altium's DRC
  dialog) before final design sign-off, fabrication release, and tapeout.**
- **Offline 2D field-solver impedance & trace slicing:** Run
  `x3 impedance <board.PcbDoc> --json` to audit every enabled impedance profile
  row, or slice actual routed copper geometry with
  `x3 impedance <board.PcbDoc> --net <NET> --svg <out.svg> --json`,
  `--diff-pair <PAIR>`, or `--point X,Y --layer <LAYER>` (board user-origin mm)
  to inspect local Z0(s) discontinuities, internal-plane antipad voids,
  coplanar ground pours, routed-trace parasitic capacitance (pF), and
  `--sweep-freq` loss/dispersion curves. For the full mathematical model,
  validation benchmarks, and uncertainty limits behind the solver, see the
  [Impedance Field Solver Deep Dive](impedance-solver.md).
- **Live vs. on-disk consistency rule:** `evaluate_impedance` and `run_drc`
  operate in-process on live Altium memory, whereas `x3` reads the **saved**
  `.PcbDoc` file on disk. Use live tools when you have unsaved in-memory edits
  (or save first with `save_documents`), and **never** run
  `--back-annotate-vias` onto a `.PcbDoc` currently open in Altium Designer.
- **Optional install:** If `x3` is not installed yet, download it optionally
  from [Altium Monkey Releases](https://github.com/wavenumber-eng/altium_monkey/releases).

---

## Altium Preferences, Advanced Settings & UI Theme (`get_preferences`, `update_preferences`)

`get_session` reports Altium's active UI theme (`ui_theme`: `"dark"` or
`"light"`, `ui_theme_name`, and `ui_theme_pending_name` if a theme change is
waiting for restart). Embedded WebView reports default to Altium's active
light/dark theme whenever `style.theme` is omitted.

Use `get_preferences` (`read`) to inspect settings across five scopes:

- `scope: "summary"` (default): UI theme, preference server inventory, key
  System/Workspace/Schematic/PCB settings, and Advanced Settings count.
- `scope: "servers"`: All loaded and well-known preference roots (`exists`,
  `read_only`, `blocked`, `section_count`).
- `scope: "server"`: List sections or read key/value pairs from a specific
  preference server (`server`, optional `section`, `keys`, `global`, `filter`,
  `limit`).
- `scope: "internal"`: Altium Advanced Settings (`filter`, `modified_only`,
  `limit`).
- `scope: "typed"`: Typed snapshots for
  `domain: "all" | "system" | "workspace" | "schematic" | "pcb" | "board"`.

Sensitive servers (`AltiumPortal`, `LicenseManager`) and
secret/token/password/credential/license keys are blocked or redacted
(`"[REDACTED]"`).

Use `update_preferences` (`session`) to change `server` or `internal` settings
safely:

- **Preview and stale-value checks:** Supports `dry_run: true` and per-entry
  `expect` checks so nothing changes if a setting differs from what you read.
- **Backups and rollback:** Pass `backup_path` to save a pre-change backup
  (`.dxpprf` on Altium 26.1+, or INI snapshot on AD24/AD25). Every response also returns
  `previous_values[]` for easy one-call rollback.
- **Read-only and security checks:** Respects Altium's read-only preference lock
  and blocks changes to sensitive auth/license servers.
- **Live apply status:** Reloads the affected server when `apply_live: true` and
  reports `apply_status` honestly (`"applied_live"`, `"restart_required"`, or
  `"dry_run"`).

```json
{
  "scope": "server",
  "dry_run": false,
  "apply_live": true,
  "entries": [
    {
      "server": "SCH",
      "section": "General",
      "key": "AutoBackupTime",
      "type": "int",
      "value": 15,
      "expect": 10
    }
  ]
}
```
