# Schematic Authoring

Agent Monkey supports live schematic editing on open `.SchDoc` sheets through
`create_objects`, `update_objects`, `delete_objects`, and `annotate_schematics`.
Every batch records a single Altium Undo step (`1 call = 1 Ctrl+Z`) without
saving files behind your back.

## Three Ways to Place Components

### 1. Build a Part Directly on the Sheet (No `.SchLib` Needed)

In Altium Designer, a placed schematic component holds the same child primitives
as a symbol in a `.SchLib`. Omit `library` and attach child `pin`, body graphics
(`rectangle`, `rounded_rectangle`, `line`, `polyline`, `polygon`, `arc`,
`ellipse`, `text`), `parameter`, and `footprint_link` objects via
`parent: "@ref"` in one call:

```json
{
  "document_path": "C:\\Designs\\Demo\\Power.SchDoc",
  "units": "mil",
  "objects": [
    {
      "kind": "component",
      "ref": "u1",
      "location": { "x": 2000, "y": 2000 },
      "lib_reference": "CUSTOM_LDO",
      "designator": "U?",
      "comment": "3V3",
      "pins_moveable": true
    },
    {
      "kind": "rectangle",
      "parent": "@u1",
      "corner1": { "x": 1700, "y": 1800 },
      "corner2": { "x": 2300, "y": 2200 },
      "color": "#800000",
      "area_color": "#FFFFB0",
      "filled": true
    },
    {
      "kind": "pin",
      "parent": "@u1",
      "location": { "x": 1700, "y": 2100 },
      "length": 200,
      "rotation": 180,
      "designator": "1",
      "name": "VIN",
      "electrical_type": "POWER"
    },
    {
      "kind": "pin",
      "parent": "@u1",
      "location": { "x": 2300, "y": 2100 },
      "length": 200,
      "rotation": 0,
      "designator": "2",
      "name": "VOUT",
      "electrical_type": "POWER"
    },
    {
      "kind": "footprint_link",
      "parent": "@u1",
      "model_name": "SOT-23",
      "is_current": true
    }
  ]
}
```

Parts built directly on a sheet use **sheet coordinates** directly for child
pins and body graphics (unlike PCB component creation, which uses
component-relative offsets), and record `source_library: "*"` so engineers
always know they were created locally on the sheet.

### 2. Place From a Library (Including Unsaved `.SchLib`)

Pass `library` (absolute path to a `.SchLib`, including any open unsaved
`.SchLib` in memory or a starter symbol in `libraries/symbols/`) plus
`lib_reference`:

```json
{
  "document_path": "C:\\Designs\\Demo\\Power.SchDoc",
  "units": "mil",
  "objects": [
    {
      "kind": "component",
      "location": { "x": 3000, "y": 2100 },
      "library": "C:\\Designs\\Demo\\Project.SchLib",
      "lib_reference": "R_2P",
      "designator": "R?",
      "comment": "10k",
      "rotation": 0
    }
  ]
}
```

### 3. Place From Altium 365 Cloud

Pass `source_kind: "cloud"` alongside `item_guid`, `revision_guid`, or `hrid`
(plus optional `vault_guid`). Agent Monkey resolves the cloud component
non-modally (`edmsWait` / vault cache), preserves full A365
`vault_guid`/`item_guid`/`revision_guid` metadata in a single `Ctrl+Z` Undo
step, and supports `dry_run: true`:

```json
{
  "document_path": "C:\\Designs\\Demo\\Power.SchDoc",
  "units": "mil",
  "objects": [
    {
      "kind": "component",
      "location": { "x": 4000, "y": 2100 },
      "source_kind": "cloud",
      "hrid": "CMP-00123",
      "designator": "U?",
      "rotation": 0
    }
  ]
}
```

Use **`sync_cloud_components`** (`check_status` / `update_revisions`) to keep
placed cloud components aligned with newer workspace revisions (see
[Altium 365 & Cloud Workspace](a365.md)).

## Editing Placed Symbols In-Place

- **Placed `component` fields:** Use `update_objects` to move, rotate, mirror,
  rename (`designator`, `comment`, `description`), swap `lib_reference`, switch
  active `part` or `display_mode`, update `designator_font_*`/`comment_font_*`,
  or toggle `pins_moveable`, `component_kind`, and `locked`.
- **Locks & same-call unlock:** `pins_moveable` controls Altium's UI pin-move
  lock, whereas `locked: true` on a component or child primitive blocks edits
  until unlocked. You can unlock an object and edit it in the **same**
  `update_objects` batch (`set: { "locked": false, ... }`).
- **Child pins, body graphics & `footprint_link`:** Move, rotate, resize,
  rename, retype, unlock, update fonts/alternate pin functions
  (`defined_functions`, `selected_functions`), or set IEEE symbols
  (`symbol_inner`, `symbol_outer`, `symbol_inner_edge`, `symbol_outer_edge`) on
  child `pin`s; edit child body graphics (`rectangle`, `rounded_rectangle`,
  `polygon`, `arc`, `ellipse`, `line`, `polyline`, `text`); and create, update,
  or delete `footprint_link`s directly on any placed component.
  - **`expect` note for pin IEEE symbols:** `query_objects` omits
    `symbol_inner`/`symbol_outer`/`symbol_inner_edge`/`symbol_outer_edge` when
    they are `"NONE"`; pass `"NONE"` or `""` in `expect` when adding an IEEE
    symbol (and in `set` to clear it).
  - **Library-divergence note:** Updating or deleting child pins or body
    graphics on a component linked to a source library adds a receipt `note`
    that local sheet geometry now differs from the source `.SchLib`.
- **`text_frame` updates:** Update `text_frame` objects directly with
  `update_objects` (corners, `text`, colors, `filled`/`transparent`,
  `line_width_size`, `font_*`, and `locked`).

```json
{
  "document_path": "C:\\Designs\\Demo\\Power.SchDoc",
  "units": "mil",
  "changes": [
    {
      "id": "PINQWRTY",
      "expect": { "locked": true, "symbol_outer_edge": "NONE" },
      "set": { "locked": false, "symbol_outer_edge": "CLOCK" }
    }
  ]
}
```

## Sheet-Level, Component, Pin, and Directive Parameters

- **Sheet-level parameters** (title block fields like `Title`, `Revision`,
  `DrawnBy`, `DocumentNumber`, or custom sheet parameters): `query_objects`
  lists them with `parent: ""` and `kind: "parameter"`. Create, update, and
  delete them directly with `create_objects` (omit `parent` or pass
  `parent: ""`), `update_objects`, and `delete_objects`.
- **Component, pin, `parameter_set`, and `sheet_symbol` parameters:** pass the
  owner's `id` or `@ref` as `parent`.

## Wiring, Hierarchy & Annotation

- **Create, update, and delete:**
  - **Connectivity:** `wire`, `bus`, `bus_entry`, `junction`, `net_label`,
    `port`, `power_port`, `off_sheet_connector`, `no_erc`, `parameter_set`
  - **Hierarchy:** `sheet_symbol`, `sheet_entry` (`entry_side`: `LEFT` | `RIGHT`
    | `TOP` | `BOTTOM`, `distance_from_top`, `io_type`)
  - **Markup & graphics:** `note`, `text`, `line`, `polyline` at top-level on
    the sheet; `rectangle`, `rounded_rectangle`, `polygon`, `arc`, `ellipse`,
    `line`, `polyline`, `text` as child body graphics with `parent` pointing to
    a `component`
- **Query, update, and delete only (existing sheet objects):** `text_frame`,
  `harness_entry`, and top-level `rectangle`, `rounded_rectangle`, `polygon`,
  `arc`, `ellipse`.
- **Annotation (`annotate_schematics`):** Assigns predictable sequential
  designators (`R1`, `C1`, `U1`, ...) to unannotated `?` components across
  project sheets without opening Altium's modal dialog, reports existing
  duplicates, and supports `dry_run: true`.
