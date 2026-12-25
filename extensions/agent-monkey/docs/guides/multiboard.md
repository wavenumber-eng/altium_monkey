# Multi-Board Design (`.PrjMbd`, `.MbsDoc`, `.MbaDoc`)

Agent Monkey extends its project and object tools to Altium Multi-Board
projects (`.PrjMbd`), Multi-Board Schematics (`.MbsDoc`), and Multi-Board 3D
Assemblies (`.MbaDoc`).

---

## Headless Multi-Board Inspection with `x3` (Avoiding `.MbaDoc` UI Stalls)

Opening a large Multi-Board project (`.PrjMbd`) or 3D Multi-Board Assembly
(`.MbaDoc`) inside Altium Designer can stall Altium's UI thread for minutes.
Altium initializes its 3D CAD engine sequentially on the STA UI thread whenever
an `.MbaDoc` opens or compiles, and repeated **C0 board slots** (for example,
10-up identical card slots sharing one child `.PcbDoc`) do **not** share OCCT
`.xbf` tessellation caches — forcing Altium to re-parse hundreds of ASCII STEP
models on open (the *`.xbf` cache cliff*).

When the optional companion CLI **`x3`** is installed (check
`get_session.companion_tools.x3.available`; see the full
[`x3` Companion CLI Guide](x3-cli.md)), run headless `x3` commands on
saved files **first** before opening heavy Multi-Board projects or assemblies
in Altium:

| Goal | Best Tool | Why |
| --- | --- | --- |
| Discover `.PrjMbd` / child `.PrjPcb` hierarchy on disk | **`x3 inspect projects`** | Instant read-only workspace discovery with zero Altium UI load. |
| Compile a saved `.PrjMbd` and inspect full system netlists, alias mismatches & C0 fanout | **`x3 compile C:\Designs\System\System.PrjMbd`** and **`x3 inspect system-nets C:\Designs\System\System.PrjMbd --json`** | Compiles the full multi-board system headlessly in milliseconds without touching `.MbaDoc` 3D models. |
| Inspect `.MbaDoc` 3D parts, poses (`mm`/deg), mates, and uncached STEP / `.xbf` cache health | **`x3 inspect mba C:\Designs\System\Assembly.MbaDoc --json`** *(or pass `C:\Designs\System\System.PrjMbd`)* | Reads `.MbaDoc` ZIP archives directly off-UI and flags uncached C0 slots and stall-risk payloads before anyone opens the file in Altium. |
| Live `.MbsDoc` review with unsaved edits, Altium System ERC, or embedded `multiboard_system` report | **`get_multiboard_system`** | Compiles **only** the `.MbsDoc` via `IDocument.DM_Compile()` (never compiling `.MbaDoc`), reads pinned live `ISdDocument`, and opens Monkey Kit reports. |
| Safe cross-board net rename with `Ctrl+Z` Undo | **`refactor_net`** | Live schematic edits across open child boards that stop automatically on C0 fanout or net collisions. |
| 3D assembly sync, STEP export, or B-Rep clearance on an **already-open** `.MbaDoc` | **`manage_multiboard_assembly`** | Uses Altium's live 3D engine only when the engineer explicitly opens the `.MbaDoc` (`measure_clearance` is bounded by a 30-second UI-thread budget). |

```powershell
x3 inspect projects
x3 compile C:\Designs\System\System.PrjMbd
x3 inspect system-nets C:\Designs\System\System.PrjMbd --json
x3 inspect mba C:\Designs\System\Assembly.MbaDoc --json
x3 inspect mba C:\Designs\System\System.PrjMbd --json
```

### Built-In Safety Checks

- **Off-UI `.MbaDoc` check on `open_project`:** Before dispatching
  `open_project` to Altium's UI thread, Agent Monkey inspects the ZIP central
  directory of `.MbaDoc` files referenced by a `.PrjMbd` (metadata only,
  `<15 ms`, zero decompression) and attaches advisory `warnings[]` whenever an
  assembly is large (`>= 25 MiB` uncompressed) or hits the uncached STEP cliff
  (`>= 25` uncached `.stp`/`.step` entries or `>= 20 MiB` uncached STEP).
- **Never auto-opens `.MbaDoc` or `.IntLib`:** `focus_project`,
  `open_document`, `query_objects`, and `manage_multiboard_assembly` never
  auto-open a closed `.MbaDoc` (returning `409 mba_not_open` with exact
  `get_multiboard_system` and `x3` commands).
- **No accidental `.MbaDoc` compile backdoors:** `get_multiboard_system`
  compiles only the `.MbsDoc` document (`IDocument.DM_Compile()`), and
  single-board `review_live_design` / `get_netlist` reject `.PrjMbd` inputs
  with `400 invalid_input` steering callers to `get_multiboard_system` or `x3`.
- **Bounded 3D clearance checks:** `manage_multiboard_assembly`
  (`action: "measure_clearance"`) enforces a 30-second UI-thread wall-clock
  budget; if exceeded, it stops cleanly, reports the best clearance measured so
  far, sets `truncated: true`, and appends a warning.

---

## Opening & Managing Multi-Board Projects

- `open_project`, `list_projects`, `focus_project`, `list_project_documents`,
  `manage_project_parameters`, and `manage_project_variants` work directly on
  `.PrjMbd` projects.
- `create_document` accepts `kind: "mbs"` (`.MbsDoc`) and `kind: "mba"`
  (`.MbaDoc`) to create new multi-board documents in memory and attach them to
  an open `.PrjMbd`.
- `add_document` attaches existing `.MbsDoc` and `.MbaDoc` files on disk.

---

## Multi-Board Schematics (`.MbsDoc`) & System Netlist (`get_multiboard_system`)

Agent Monkey reads live `.MbsDoc` documents directly from Altium's system design
model:

- Use `query_objects` on an `.MbsDoc` to list system-level modules
  (`kind: "module"`) and inter-board connections (`kind: "connection"`).
- Use **`get_multiboard_system`** on an open `.PrjMbd` to build the full
  cross-board **Union-Find system netlist**:
  - Resolves every system net and lists each board's local net name (flagging
    `has_alias_mismatch` when boards name the same signal differently, such as
    `I2C-SDA0` vs `SYS-I2C-SDA`).
  - Finds **C0 repeated-board groups** (`c0_shared_groups`, where multiple
    modules like `SLOT1..SLOT10` share one child `.PrjPcb`) and flags
    **`repeated_board_fanout`** warnings.
  - Reports `.MbsDoc` pin/net name conflicts and runs Multi-Board System ERC
    when supported by your Altium version (`Altium 26.12+`).
  - Pass **`open_report: true`** to open the interactive `multiboard_system`
    HTML report under `<project_dir>/.agent_monkey/reports/` (SVG topology,
    shared-board warning banner, searchable system netlist, and alias table).

```json
{
  "project_path": "C:\\Designs\\System\\System.PrjMbd",
  "run_system_erc": true,
  "open_report": true,
  "report_file_name": "system-netlist.html"
}
```

---

## Safe Cross-Board Net Refactoring (`refactor_net`)

When different boards name the same system signal differently, **`refactor_net`**
renames a net across all schematic net identifiers (`net_label`, `port`,
`sheet_entry`, `off_sheet_connector`, `power_port`, `harness_entry`, and hidden
pin net names) on either a single `.PrjPcb` or across open child projects of a
`.PrjMbd`:

- **Dry run by default (`dry_run: true`):** Previews every per-sheet edit
  (`edits[]`) and any detected `hazards[]` before changing anything in memory.
- **Built-in safety checks:**
  - Stops if renaming touches a **C0 shared child `.PrjPcb`** used by multiple
    modules unless you explicitly pass `allow_c0_fanout: true`.
  - Stops if `new_name` **already exists** as a compiled net on any target board
    (which would accidentally short two nets together) unless you explicitly
    pass `allow_net_collision: true`.
- **Clean Undo, no auto-save:** Applies edits as one Ctrl+Z Undo step per
  `.SchDoc` (never auto-saving), then recompiles child projects.

```json
{
  "project_path": "C:\\Designs\\System\\System.PrjMbd",
  "old_name": "I2C-SDA0",
  "new_name": "SYS-I2C-SDA",
  "dry_run": true
}
```

### Targeted Schematic-Level Renaming (`query_objects` + `update_objects`)

When you only want to rename specific ports, sheet entries, net labels,
off-sheet connectors, power ports, or harness entries on one `.SchDoc` (for
example, fixing one alias mismatch without touching the rest of the project):

1. Call `query_objects` with `filter: { "net": "I2C-SDA0" }` — Agent Monkey
   returns matching `net_label`, `port`, `sheet_entry`, `off_sheet_connector`,
   `power_port`, and `harness_entry` objects (each with `net`, `name`/`text`,
   and `id`).
2. Call `update_objects` passing either `"name"` or `"text"` in `set` and
   `expect` — Agent Monkey updates both `Name` and `Text` on `port`,
   `sheet_entry`, and `harness_entry` in a single Ctrl+Z Undo step.

---

## Multi-Board Assemblies (`.MbaDoc`) & Assembly Actions (`manage_multiboard_assembly`)

> **3D Performance Note:** Opening or updating a large multi-board 3D assembly (`.MbaDoc`) rebuilds 3D STEP geometry on Altium's UI thread and can pause Altium for 30–120+ seconds. To avoid surprise freezes during routine electrical reviews, Agent Monkey **never auto-opens a closed `.MbaDoc`** (it returns `mba_not_open` until the file is open in Altium). Use `get_multiboard_system` on the `.PrjMbd` for fast electrical/netlist reviews, and only run `manage_multiboard_assembly` when you explicitly want 3D mechanical updates, clearance checks, or STEP exports (preview with `dry_run: true` first).

Multi-Board Assembly positions and 3D poses always use **millimetres**
(`units: "mm"`, `z` in mm, and `Rz * Ry * Rx` Euler rotations `rotation_x`,
`rotation_y`, `rotation_z` in degrees) relative to `assembly_origin`.

### Sync Child PCBs, Export 3D STEP & Measure 3D Clearance (`manage_multiboard_assembly`)

| Action | Behavior |
| --- | --- |
| `"update_all_parts"` | Syncs all child PCB changes into the 3D assembly. |
| `"update_part"` | Updates one specific assembly part (`part_name`). |
| `"export_step"` | Exports the full multi-board 3D assembly STEP file to `output_path` (`.step` / `.stp`). |
| `"measure_clearance"` | Measures minimum 3D mechanical clearance in mm between `part_name` and `part_name_b` (bounded by a 30-second UI-thread wall-clock budget; sets `truncated: true` if exceeded). |

### Inspect Parts & Mates

```json
{
  "document_path": "C:\\Designs\\System\\Assembly.MbaDoc",
  "units": "mm",
  "filter": { "kinds": ["part", "mate"] }
}
```

### Add a Board or STEP Part to an Assembly

```json
{
  "document_path": "C:\\Designs\\System\\Assembly.MbaDoc",
  "units": "mm",
  "objects": [
    {
      "kind": "part",
      "source_document": "C:\\Designs\\System\\DaughterCard.PcbDoc",
      "location": { "x": 0, "y": 0 },
      "z": 12.5,
      "rotation_z": 90
    }
  ]
}
```

### Reposition a Part (`update_objects`) or Remove Parts/Mates (`delete_objects`)

- **When `.MbaDoc` is already open in Altium:** `update_objects` calls
  `SetPartTransform` on the live 3D scene and runs in **milliseconds without
  re-tessellating STEP models** (no UI freeze). Pass `expect` checks on
  `location`, `z`, `rotation_x`, `rotation_y`, and `rotation_z` to move or
  rotate parts safely. Use `delete_objects` with `part:<id>` or `mate:<id>` to
  remove parts or mates. (By contrast, `create_objects` adding a new
  `.PcbDoc`/`.step` part or `manage_multiboard_assembly` `update_all_parts` /
  `export_step` does run heavy 3D geometry work on Altium's UI thread.)
- **When `.MbaDoc` is closed (zero UI stall):** If you want to reposition parts
  without opening a heavy `.MbaDoc` in Altium's 3D editor, use public
  `altium-monkey` Python (`AltiumMbaDoc.from_file(...).write_poses(...)`) to
  atomically update `*.partjson` transforms on disk in milliseconds. Only write
  offline while the `.MbaDoc` is **closed** in Altium, and note that offline
  pose writes do not re-solve live Altium 3D mates.

### Visual Capture of 3D Assemblies

`capture_view` on an open `.MbaDoc` saves a screenshot of the active 3D assembly
viewport and returns a size-capped PNG image block over MCP.
