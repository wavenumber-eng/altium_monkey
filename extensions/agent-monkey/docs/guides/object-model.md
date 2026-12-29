# Unified Object Model & Safety

Agent Monkey represents schematic sheets (`.SchDoc`), PCB boards (`.PcbDoc`),
symbol libraries (`.SchLib`), footprint libraries (`.PcbLib`), and multi-board
documents (`.MbsDoc`, `.MbaDoc`) with one flat object model and six core tools:
`query_objects`, `create_objects`, `update_objects`, `delete_objects`,
`get_selection`, and `show_objects` (plus `create_document` and `add_document`).

## Flat Identity and Hierarchy

Every object returned by `query_objects` or `get_selection` carries three base
fields alongside its kind-specific properties:

| Field | Meaning |
| --- | --- |
| `id` | Stable handle accepted by every object tool |
| `kind` | Singular snake_case object kind (`component`, `pin`, `pad`, `track`, `union`, `layer`, ...) |
| `parent` | The `id` of the owning object (a pin's or pad's component, a parameter's component, a sheet entry's sheet symbol), or `""` for top-level objects |

Results are flat: a component's pins, pads, parameters, and footprint graphics
follow the component in order, each naming the component's `id` as `parent`.

### How `id` Works

| Object | `id` Format | Persistence |
| --- | --- | --- |
| Schematic sheet objects (`.SchDoc`) | Altium unique ID (e.g. `QWTRKBNA`) | Saved with the `.SchDoc` |
| Board primitives & components (`.PcbDoc`) | Altium primitive GUID (e.g. `{A1B2C3D4-...}`) | Survives moves, Undo, save, and reopen |
| Board outline (`.PcbDoc`) | `"board_outline"` | Permanent singleton ID |
| Board unions (`.PcbDoc`) | `union:<N>` | Session-only (Altium may renumber on Undo or reopen; find unions again by `name`) |
| Board layers (`.PcbDoc`) | Standard layer name (e.g. `TOP`, `MID3`, `TOPOVERLAY`, `MECHANICAL13`) | Permanent layer name |
| Symbol library objects (`.SchLib`) | Altium unique ID (`sym:<name>` fallback for `symbol`, `<parent>:fp:<idx>` fallback for `footprint_link`) | Saved with the `.SchLib` |
| Footprint library objects (`.PcbLib`) | Altium primitive GUID (`fp:<name>` fallback for `footprint`) | Saved with the `.PcbLib` |
| Multi-board objects (`.MbsDoc`, `.MbaDoc`) | Altium object ID / GUID | Saved with the multi-board document (`.MbsDoc` is read-only) |

> **Tip:** Layer filters and inputs accept standard names (`MECHANICAL13`),
> Altium display names (`Mechanical 13`), underscored spellings (`MECHANICAL_13`),
> or the board's custom layer name (`Assembly Top`, `GND2`).

### PCB Component ECO, Parameter & Pad-Net Fields

Board `component` objects support full ECO provenance and metadata fields
across `query_objects`, `create_objects`, and `update_objects`:

| Field | Operations | Purpose |
| --- | --- | --- |
| `source_unique_id` | query, create, update | Originating compiled schematic component `UniqueId` (used by `compare_sch_pcb`, `link_components`, and `update_pcb`) |
| `source_hierarchical_path` | query, create, update | Schematic sheet hierarchy path for multi-channel designs |
| `source_component_library` | query, create, update | Source schematic component library name recorded by ECO |
| `source_lib_reference` | query, create, update | Source schematic library reference / design item ID recorded by ECO |
| `source_footprint_library` | query, create, update | Source PCB footprint library name recorded by ECO |
| `description` | query, create, update | Component source description string |
| `parameters` | query, create, update | `Record<string>` map of PCB component user parameters (patch on update; remove keys via `remove_parameters`) |
| `pad_nets` | create | `Record<string>` mapping pad designators (e.g. `"1"`) to net names on `create_objects` (applied after inline child pads are created; missing nets are created and refreshed automatically) |

## Units, Origins, and Grid Precision

- **`units`:** Every object tool takes `units`: `"mil"` (default, matching
  Altium), `"mm"`, or `"nm"`. Field names carry no unit suffix (`x`, `y`,
  `line_width`, `radius`).
- **Grid exactness:** Coordinates sit on Altium's `0.0001 mil` (`2.54 nm`)
  internal grid; inputs snap cleanly to that grid.
- **Coordinate origins:**
  - **Boards (`.PcbDoc`):** Measured from the board's **user origin**, matching
    Altium's rulers and status bar.
  - **Sheets (`.SchDoc`):** Measured from the sheet's bottom-left corner.
  - **Libraries (`.SchLib`, `.PcbLib`):** Measured from the symbol or footprint
    `library_origin` (`(0, 0)`).
  - **Multi-board assemblies (`.MbaDoc`):** Measured in `mm` from the
    `assembly_origin`.
- **Angles:** Degrees, counter-clockwise.
- **Document frame:** Every object query, selection, and edit receipt begins with
  a `document` block reporting `path`, `kind`, `units`, `origin`, `extent`, and
  (when available) `snap_grid`.

## Filtering & Pagination

`query_objects` accepts a `filter` object whose clauses combine with logical AND
(`limit` defaults to `200`, maximum `500`, paged via `offset` and `has_more`):

- `kinds` — filter by object kind(s)
- `ids` — fetch specific object IDs
- `parents` — fetch children of specific parent IDs
- `layers` — board objects on named layers (and the `layer` objects themselves)
- `nets` — case-insensitive net filter (board copper; sheet labels, ports, sheet entries, harness entries, power ports, off-sheet connectors)
- `unions` — members of specified board union IDs
- `area` — objects whose bounding box overlaps `{ left, bottom, right, top }`
- `text` — case-insensitive substring match against designator, name, text, value, or comment

## Safe Live Editing Guarantees

Every edit call (`create_objects`, `update_objects`, `delete_objects`) is built
for interactive human-agent co-design:

1. **Whole-call check before editing:** Every item is checked against the live
   document before anything changes. If anything is wrong, nothing changes and
   the error lists every problem found.
2. **Dry runs (`dry_run: true`):** Runs the exact same checks and returns a
   preview `agent_monkey.edit_receipt` without touching Altium memory.
3. **Stale-edit check (`expect`):** Every change in `update_objects` must list
   the current values of the fields it changes in `expect`. If you edited the
   design in Altium since the agent read it, the call fails instead of
   overwriting your work.
4. **One call = one Ctrl+Z Undo step:** Schematic, board, `.SchLib`, and
   `.PcbLib` batches record a single Undo step (regardless of which editor tab
   is active), and compiled project checks see schematic edits right away.
5. **Modified and unsaved:** Agent Monkey never auto-saves your design files.
   You stay in control to review, Undo, or Save in Altium.
6. **Parent + children in one call (`@ref`):** Give a new parent object (such as
   a `symbol`, `footprint`, `component`, `union`, or `sheet_symbol`) a `"ref"`
   and point child objects to `"@ref"` in the same call — creating all of them
   in one Undo step.
7. **Lock protection & same-call unlock:** Objects with `locked: true` (or PCB
   primitives whose parent component is `locked: true`) refuse edits until
   unlocked. You can unlock and edit an object in the same `update_objects`
   batch (`set: { "locked": false, ... }`).
8. **Multi-part component rules:** Because Altium resolves compiled properties
   from the lowest-numbered part on a multi-part component, `parameter`,
   `comment`, `description`, and `component_kind` edits must update all parts of
   that component on the same sheet together.

### Actions Outside Altium Undo

Altium itself does not record these actions on the Undo stack. Agent Monkey
always flags them in the receipt's `notes` / `warnings`:

- Enabling a disabled mechanical layer by drawing on it.
- Renaming an existing board union.
- Creating, updating, reordering, importing, or deleting PCB design rules via
  `manage_design_rules` (Altium's `PCB:Undo` reverts geometric primitives, not
  `IPCB_Rule` objects; use `dry_run: true`, `export_rul` snapshots, or close
  without saving to discard).
- Updating Online/Batch DRC options via `manage_drc_options`.
- Modifying board stackups, layers, substacks, impedance profiles, via spans,
  or pin pairs via `manage_layer_stack` (Altium's Layer Stack Manager commits
  directly outside `PCB:Undo`; use `dry_run: true`, export a `.stackup` backup
  via `export_stackup`, or close without saving to discard).
- Adding a new document via `create_document` or `add_document` (to revert,
  remove the unsaved document from the project without saving).

## Practical Guidance for AI Agents

- **Always query before editing:** Read current object `id`s and field values
  with `query_objects` first so `update_objects` `expect` checks match live
  state.
- **Find unions by `name`, not index:** Board primitive GUIDs survive Undo,
  save, and reopen, but `union:<N>` indexes can be renumbered after Undo or
  reopen.
- **Wire to schematic pin `hotspot`, not `location`:** A schematic pin's
  `location` is where it meets the symbol body; `hotspot` is the electrical
  wire-connection tip.
- **Use `get_netlist` for schematic connectivity:** Raw schematic `wire` objects
  do not carry net names until the project is compiled.
- **PCB component children use component-relative offsets on create, board
  coordinates on update:** When creating child primitives under a PCB
  `component` (`parent: "@u1"` or `parent: "<existing_component_id>"`), give
  child coordinates relative to the component's `location`; `query_objects` and
  `update_objects` always use board coordinates from the user origin. On
  `.SchDoc`, direct component children use sheet coordinates directly.
- **Run `repour_polygons` after copper edits:** Adding or moving traces, pads,
  or polygons does not automatically re-pour neighboring copper pours; call
  `repour_polygons` before running `run_drc`.
- **Multi-Board assembly poses are always in millimetres:** `.MbaDoc` `part`
  positions (`x`, `y`, `z`) are reported and accepted in `mm` with rotations in
  degrees (`rotation_x`, `rotation_y`, `rotation_z`).
- **Handle `503 altium_busy`:** If a modal dialog is open in Altium Designer,
  Agent Monkey refuses queued UI work right away with `503 altium_busy` instead
  of hanging. Ask the engineer to close the dialog and retry.
