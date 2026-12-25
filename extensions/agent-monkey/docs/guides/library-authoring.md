# Library Authoring (.SchLib & .PcbLib)

Agent Monkey extends the unified Object API (`create_document`, `query_objects`,
`create_objects`, `update_objects`, `delete_objects`, `get_selection`,
`show_objects`) directly into Altium Designer's live schematic libraries
(`.SchLib`) and footprint libraries (`.PcbLib`).

Libraries can live inside an open project **or** be open as standalone free
documents in Altium Designer.

## Creating a New Schematic Library

Use `create_document` with `kind: "schlib"`:

```json
{
  "project_path": "C:\\Designs\\Demo\\Demo.PrjPcb",
  "file_name": "Project.SchLib",
  "kind": "schlib"
}
```

Altium starts every new `.SchLib` with a blank `Component_1` placeholder. When
you create your first real `symbol` with `create_objects`, Agent Monkey removes
`Component_1` automatically if it still has zero pins and zero body graphics,
and notes that in the receipt.

## Authoring a Symbol in One Call (`@ref`)

A single `create_objects` call can create a `symbol`, its body graphics, its
`pin`s, pin-level or symbol-level `parameter`s, and its `footprint_link`s in
**one Ctrl+Z Undo step**:

```json
{
  "document_path": "C:\\Designs\\Demo\\Project.SchLib",
  "units": "mil",
  "objects": [
    {
      "kind": "symbol",
      "ref": "reg",
      "name": "LDO_3V3",
      "designator": "U?",
      "comment": "LDO_3V3",
      "description": "3.3V Low-Dropout Regulator",
      "part_count": 1,
      "component_kind": "STANDARD"
    },
    {
      "kind": "rectangle",
      "parent": "@reg",
      "corner1": { "x": -300, "y": -200 },
      "corner2": { "x": 300, "y": 200 },
      "line_width_size": "SMALL",
      "color": "#800000",
      "area_color": "#FFFFB0",
      "filled": true
    },
    {
      "kind": "pin",
      "ref": "p1",
      "parent": "@reg",
      "location": { "x": -300, "y": 100 },
      "length": 200,
      "rotation": 180,
      "designator": "1",
      "name": "VIN",
      "electrical_type": "POWER"
    },
    {
      "kind": "pin",
      "ref": "p2",
      "parent": "@reg",
      "location": { "x": -300, "y": -100 },
      "length": 200,
      "rotation": 180,
      "designator": "2",
      "name": "GND",
      "electrical_type": "POWER"
    },
    {
      "kind": "pin",
      "ref": "p3",
      "parent": "@reg",
      "location": { "x": 300, "y": 100 },
      "length": 200,
      "rotation": 0,
      "designator": "3",
      "name": "VOUT",
      "electrical_type": "POWER"
    },
    {
      "kind": "parameter",
      "parent": "@reg",
      "name": "MPN",
      "value": "LDO-3V3-SOT23",
      "hidden": true
    },
    {
      "kind": "footprint_link",
      "parent": "@reg",
      "model_name": "SOT-23-3",
      "is_current": true
    }
  ]
}
```

### Automatic Symbol Rules

- **Body graphics before pins:** Regardless of array order inside `objects`,
  Agent Monkey creates `symbol` first, then body graphics (`rectangle`,
  `rounded_rectangle`, `polygon`, `ellipse`, `arc`, `polyline`, `line`, `text`),
  then `pin`s, then `parameter`s and `footprint_link`s. Pins always draw on top
  of filled symbol bodies.
- **Multi-part ownership:** On multi-part symbols (`part_count > 1`), omitting
  `part` marks a child graphic or pin shared across all sub-parts (`part: 0`).
  On single-part symbols (`part_count: 1`), omitted `part` defaults to `1` so
  Altium renders fills and bounds cleanly. Pass `part: 1`, `part: 2`, and so on
  for part-specific pins or graphics.
- **Designator templates:** Symbol designators normalize to Altium's `?` suffix
  automatically (`"R"` or `"R1"` becomes `"R?"`; empty becomes `"U?"`).
- **Hex colors:** Pass standard `#RRGGBB` hex strings for `color` and
  `area_color`; Agent Monkey converts to and from Altium's BGR color integer
  automatically.
- **Pin hotspots:** Every `pin` returned by `query_objects` reports both its
  body attachment `location` and its electrical wire-connection `hotspot`
  (`location + length` along `rotation`).

## Supported `.SchLib` Object Kinds

| Kind | Parent | Key Fields |
| --- | --- | --- |
| `symbol` | `""` | `name`, `designator`, `comment`, `description`, `part_count`, `display_mode_count`, `component_kind`, `locked` |
| `pin` | `symbol` | `location`, `hotspot`, `length`, `rotation` (0/90/180/270), `designator`, `name`, `electrical_type`, `hidden`, `hidden_net_name`, `show_name`, `show_designator`, `part`, `description`, `color`, `locked`, `symbol_inner`, `symbol_outer`, `symbol_inner_edge`, `symbol_outer_edge`, `name_font_*`, `name_color`, `designator_font_*`, `designator_color`, `defined_functions`, `selected_functions` |
| `rectangle`, `rounded_rectangle` | `symbol` | `corner1`, `corner2`, (`corner_x_radius`, `corner_y_radius`), `line_width_size`, `color`, `area_color`, `filled`, `transparent`, `part`, `locked` |
| `line`, `polyline`, `polygon` | `symbol` | `start`/`end` or `points`, `line_width_size`, `color`, (`area_color`, `filled`, `transparent`), `part`, `locked` |
| `arc`, `ellipse` | `symbol` | `center`, `radius`, (`secondary_radius` or `start_angle`/`end_angle`), `line_width_size`, `color`, (`area_color`, `filled`, `transparent` on `ellipse`), `part`, `locked` |
| `text` | `symbol` | `location`, `text`, `rotation`, `mirrored`, `color`, `justification`, `font_*`, `part`, `locked` |
| `parameter` | `symbol` or `pin` | `name`, `value`, `hidden`, `location`, `rotation`, `color`, `justification`, `autoposition`, `font_*`, `locked` |
| `footprint_link` | `symbol` | `model_name`, `library`, `description`, `is_current` |

## Bundled Starter Generic Libraries

Agent Monkey includes a ready-to-use set of generic parts so agents can attach
them via `add_document` or place them right away:

- **36 generic schematic symbols** under `libraries/symbols/` — resistors,
  capacitors, inductors, diodes and LEDs, BJTs, MOSFETs, op-amps, fuses,
  switches, and test points.
- **16 standard SMD footprints** under `libraries/footprints/` — `0402`, `0603`,
  `0805`, `1206`, and `1210` chip passives, plus `SOT-23`, `SOT223`, `SMB`,
  `SMC`, and `SOIC`.

---

## Authoring a Footprint in `.PcbLib`

Create a new footprint library with `create_document` (`kind: "pcblib"`) or
attach an existing `.PcbLib` with `add_document`. Just like `Component_1` in a
new `.SchLib`, Altium starts every new `.PcbLib` with an empty `PCBCOMPONENT_1`
placeholder, which Agent Monkey removes automatically when you create your first
real `footprint` (noting it in the receipt).

Build a complete footprint (pads, silkscreen, courtyard, keepout region, and
extruded or STEP 3D body) in one `@ref` call:

```json
{
  "document_path": "C:\\Designs\\Demo\\Project.PcbLib",
  "units": "mm",
  "objects": [
    {
      "kind": "footprint",
      "ref": "fp",
      "name": "R0603_CUSTOM",
      "description": "Custom 0603 Chip Resistor",
      "height": 0.55
    },
    {
      "kind": "pad",
      "parent": "@fp",
      "layer": "TOP",
      "location": { "x": -0.8, "y": 0 },
      "designator": "1",
      "width": 0.9,
      "height": 0.95,
      "shape": "ROUNDED_RECTANGLE",
      "corner_radius": 0.1
    },
    {
      "kind": "pad",
      "parent": "@fp",
      "layer": "TOP",
      "location": { "x": 0.8, "y": 0 },
      "designator": "2",
      "width": 0.9,
      "height": 0.95,
      "shape": "ROUNDED_RECTANGLE",
      "corner_radius": 0.1
    },
    {
      "kind": "body_3d",
      "parent": "@fp",
      "layer": "MECHANICAL13",
      "points": [
        { "x": -0.8, "y": -0.4 },
        { "x": 0.8, "y": -0.4 },
        { "x": 0.8, "y": 0.4 },
        { "x": -0.8, "y": 0.4 }
      ],
      "standoff_height": 0.0,
      "overall_height": 0.55,
      "identifier": "BODY"
    }
  ]
}
```

### Supported `.PcbLib` Object Kinds

| Kind | Parent | Key Fields |
| --- | --- | --- |
| `footprint` | `""` | `name`, `description`, `height`, `parameters`, `remove_parameters` (update-only patch/delete with `expect`) |
| `pad` | `footprint` | `layer` (`TOP`, `BOTTOM`, `MULTILAYER`), `location`, `designator`, `width`, `height`, `shape` (`CIRCLE`, `RECTANGLE`, `OCTAGONAL`, `ROUNDED_RECTANGLE`, `CUSTOM`), `rotation`, `hole` (`> 0` requires `MULTILAYER`), `plated`, `corner_radius`, `solder_mask_expansion`, `paste_mask_expansion`, `tenting_top`, `tenting_bottom`, `is_keepout` |
| `track`, `arc`, `text`, `fill` | `footprint` | Same geometry and layer fields as `.PcbDoc` |
| `region` | `footprint` | `layer`, `points`, `region_kind` (`COPPER`, `BOARD_CUTOUT`, `POLYGON_CUTOUT`, `DASHED_OUTLINE`, `CAVITY_DEFINITION`), `is_keepout` |
| `body_3d` | `footprint` | `layer`, `location`, `points` (extruded) or `step_file` (absolute `ISO-10303-21` `.step`/`.stp` path), `standoff_height`, `overall_height`, `rotation_x`, `rotation_y`, `rotation_z`, `color`, `identifier` |

### 3D Body (`body_3d`) Create & Update Rules

- **Create:** Provide either `points` (omit `location`, which is refused with
  `points`) or `step_file` (optional `location` sets the X/Y STEP offset,
  defaulting to `(0, 0)`).
- **Query & update:** `location` is the body's bounding-box center; updating
  `location` moves either an extruded or STEP body to that center. `step_file`
  and `points` cannot be set together, `points` only updates extruded bodies,
  and `rotation_x`/`rotation_y`/`rotation_z` only apply to STEP/generic bodies
  (or alongside `step_file`). When converting an extruded body to a STEP model,
  pass `expect: { "step_file": "" }`:

```json
{
  "document_path": "C:\\Designs\\Demo\\Project.PcbLib",
  "units": "mm",
  "changes": [
    {
      "id": "{B2C3D4E5-0001-0002-0003-000000000099}",
      "expect": { "step_file": "", "location": { "x": 0, "y": 0 } },
      "set": {
        "step_file": "C:\\Models\\R0603.step",
        "location": { "x": 0, "y": 0 },
        "standoff_height": 0.0,
        "rotation_z": 0
      }
    }
  ]
}
```

---

## Installed Libraries & Search (`list_installed_libraries`, `manage_installed_libraries`, `search_library_components`)

Agent Monkey gives agents non-modal access to Altium's global Installed
Libraries list, project-local libraries, and search-path libraries:

- **`list_installed_libraries`:** Returns `installed` and `available`
  (installed + project + search-path) libraries with `kind` (`schlib`, `pcblib`,
  `intlib`, `dblib`, `svndblib`), `activated`, `is_intlib`, and `guid`. Pass
  `project_path` to include project libraries.
- **`manage_installed_libraries`:** `"install"`, `"uninstall"`, `"activate"`, or
  `"deactivate"` `.SchLib`, `.PcbLib`, `.IntLib`, `.DbLib`, or `.SvnDbLib` paths
  without opening Altium's *Available File-based Libraries* dialog. Supports
  `dry_run: true`.
- **`search_library_components`:** Searches across installed and project
  libraries (or explicit `library_paths`) by component name, symbol name,
  description, or parameter value, returning matching models and parameters.

---

## Altium 365 / Managed Vault Libraries (Read-Only, Non-Modal)

Before querying cloud libraries, call **`get_session`** to check licensing and
sign-in state without popping dialogs:

- `is_licensed` / `is_viewer_mode` / `license_names` — shows whether Altium has
  an active editor license or is running in read-only Viewer mode.
- `a365_signed_in` / `workspace_connected` / `workspace_name` / `a365_user` —
  shows whether you are signed in to Altium 365 and connected to a Workspace.

When signed in and connected:
- **`list_cloud_libraries`:** Lists configured Altium 365 / Enterprise Vaults
  and their connection status.
- **`search_cloud_components`:** Runs a read-only, non-modal search with
  pagination and folder/lifecycle/parameter filters (never opens a login or
  wait dialog).
- **`get_cloud_item` / `download_cloud_item` / `browse_cloud_workspace`:**
  Inspect full item revisions, linked models, and where-used, browse workspace
  folders/lifecycles/users, or download cloud items and their linked `.SchLib` /
  `.PcbLib` / STEP files locally. See [Altium 365 & Cloud Workspace](a365.md)
  for full details.

---

## Component Source Lookup & Opening (`resolve_component_source`, `open_component_source`)

Finding where a placed schematic or PCB part actually came from can be tedious
in multi-library projects. Pass `document_path` (`.SchDoc` or `.PcbDoc`) and
`component_id` (UniqueId or designator such as `"U3"`) to:

- **`resolve_component_source`** *(read-only)*: Finds the component's symbol
  library path (`.SchLib` / `.IntLib` / `.DbLib` / `cloud`) and footprint
  library path (`.PcbLib` / `.IntLib` / `.DbLib` / `cloud`), reporting
  `symbol_editable` and `footprint_editable` without opening tabs.
- **`open_component_source`** *(session)*: Opens the resolved editable `.SchLib`
  and/or `.PcbLib` in Altium and selects that exact symbol or footprint.
  - **Non-modal `.IntLib` safety:** Altium pops a blocking *"Extract Sources /
    Install Library"* modal if you open an `.IntLib` directly. Agent Monkey
    **never** opens `.IntLib` directly; instead it reports
    `symbol_source_kind: "intlib"` (`symbol_editable: false`) and only extracts
    sources silently when you pass `extract_intlib_to` (an absolute folder
    path).
