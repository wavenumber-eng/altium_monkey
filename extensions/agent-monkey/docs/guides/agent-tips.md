# Agent Tips & Tricks (By Area)

Practical Altium Designer rules, gotchas, and workflows for AI agents using
Agent Monkey over MCP or HTTP. Agents can also fetch this guidance directly over
MCP with **`get_agent_guide`** (`topic`: `"all"`, `"schematic"`, `"pcb"`,
`"libraries"`, `"rules"`, `"multiboard"`, `"visual"`, `"altium_monkey"`, or
`"safety"`) or read the plain-text summary at **`http://127.0.0.1:8770/llms.txt`**
(standard `llms.txt` convention, loopback-only, no auth required).

---

## First-Principles Design Reviews (Beyond Altium ERC)

- **Inspect the live design via MCP first:** Call `get_session`, `list_projects`,
  `get_project_summary`, `review_live_design`, `get_netlist`, `get_bom`,
  `query_objects`, and `compare_sch_pcb` instead of reading raw project files or
  stale CSV exports on disk.
- **Look past ERC:** Altium ERC catches wiring slips, not circuit bugs. Pull the
  compilation report, live netlist, BOM, and component parameters, then check
  the schematic from first principles: power rails and sequencing, decoupling
  placement and ratings, IC pinouts and strap pins, I2C/SPI/UART pull-ups and
  termination, ESD/reverse-polarity protection, component voltage/current
  derating, and schematic-to-PCB match.
- **Avoid opening closed 3D `.MbaDoc` assemblies by accident:** Rebuilding heavy
  3D STEP assemblies blocks Altium's UI thread (especially when repeated C0
  board slots lack shared OCCT `.xbf` caches). When
  `get_session.companion_tools.x3.available` is true, inspect Multi-Board
  projects headlessly first with `x3 compile <project.PrjMbd>` and
  `x3 inspect projects|system-nets|mba`. Only inspect or update `.MbaDoc` files
  in Altium when explicitly asked for 3D mechanical checks or STEP export (and
  only when the `.MbaDoc` is already open in Altium).

---

## Schematic Authoring & Building Parts on the Sheet

- **Build parts directly on the sheet (no `.SchLib` needed):** Create a
  `component` with `"ref": "u1"` and attach child body graphics (`rectangle`,
  `rounded_rectangle`, `line`, `polyline`, `polygon`, `arc`, `ellipse`, `text`),
  `pin`s, `parameter`s, and `footprint_link`s using `"parent": "@u1"` in one
  `create_objects` call (direct sheet children take sheet coordinates).
- **In-place placed symbol, pin, lock & `text_frame` edits:** `update_objects`
  and `delete_objects` edit placed `component`s (`locked`, `pins_moveable`,
  `component_kind`, `display_mode`, `part`, `lib_reference`, `designator_font_*`,
  `comment_font_*`), child `pin`s (including IEEE symbols `symbol_inner`,
  `symbol_outer`, `symbol_inner_edge`, `symbol_outer_edge` — pass `"NONE"` or
  `""` in `expect` when unset — plus `name_font_*`/`designator_font_*` and
  `defined_functions`/`selected_functions`), child body graphics,
  `footprint_link`s, and `text_frame` objects directly. Locked objects can be
  unlocked in the same `update_objects` call (`set: { locked: false }`); edits
  or deletes on library-linked component children add a library-divergence note
  to the receipt.
- **Renaming net identifiers on one sheet:** Use
  `query_objects(filter: { nets: ["OLD_NET"] })` to find `net_label`, `port`,
  `sheet_entry`, `off_sheet_connector`, `power_port`, and `harness_entry`
  objects, and update `name` or `text` with `update_objects` (synchronizing both
  Name and Text in one Ctrl+Z step). Use `refactor_net` for project-wide or
  multi-board renames.
- **Keep body shapes behind pins:** Filled body shapes (`rectangle`,
  `rounded_rectangle`, `polygon`, `ellipse`) must sit *behind* pins so they
  never cover pin names or wire tips. Agent Monkey automatically orders body
  graphics before pins in a batch and sends new body shapes to the back when
  editing existing components.
- **Wire to `pin.hotspot`, not `pin.location`:** In Altium, `location` is where
  the pin meets the symbol body; `hotspot` is the electrical wire-connection tip
  offset outward by `length` along `rotation` (`0`, `90`, `180`, `270`).
- **Part ownership (`part_count` & `part`):** Single-part components own
  children on Part `1` (`part_count >= 1`, default `part: 1`). Multi-part
  components (`part_count > 1`) default omitted `part` to `0` (shared across all
  parts) and put per-part pins on `part: 1..N`.
- **All 11 Altium `power_port` styles:** `BAR`, `CIRCLE`, `ARROW`, `WAVE`,
  `GND_POWER` (alias `POWER_GROUND`), `GND_SIGNAL` (alias `SIGNAL_GROUND`),
  `GND_EARTH` (alias `EARTH_GROUND` / `EARTH`), `GOST_ARROW`, `GOST_BAR`,
  `GOST_GND_POWER`, `GOST_GND_EARTH`.
- **Use `get_netlist` for schematic connectivity:** Raw schematic `wire` objects
  do not carry net names until Altium compiles the project.
- **Parameters:** Sheet-level title block and custom parameters live on the
  sheet with `parent: ""`. Multi-part component parameters, `comment`, and
  `description` must be updated across all parts of that component on the same
  sheet in one call.

---

## PCB Layout, Routing, Polygons & Stackup

- **User-origin coordinates:** Board coordinates are relative to the board's
  user origin (matching Altium's rulers and status bar), unlike sheets which use
  the bottom-left sheet corner.
- **Component-relative on create vs board-absolute on update:** When creating
  child primitives under a new (`parent: "@r1"`) or existing
  (`parent: "<component_id>"`) PCB `component`, pass coordinates **relative to
  the component's `location`** (`body_3d` also auto-rotates/flips to match the
  component). `query_objects` and `update_objects` always use **board
  coordinates** from the user origin.
- **In-place PCB component child & 3D STEP edits:** `update_objects` and
  `delete_objects` edit placed component children (`pad` size, shape,
  `corner_radius`, `solder_mask_expansion`, `paste_mask_expansion`,
  `tenting_top`/`tenting_bottom`, `net`; `track`/`arc`/`text`/`fill`/`region`;
  and `body_3d` `location`, `rotation_x`/`rotation_y`/`rotation_z`, `points`,
  `color`, or embedded `step_file` replacement) in one `Ctrl+Z` Undo step.
  `primitives_locked` is Altium's UI flag and does not block API edits;
  `locked: true` on a primitive or parent component blocks edits until unlocked
  (unlockable in the same `update_objects` call). Built-in designator/comment
  texts cannot be deleted (toggle `designator_visible`/`comment_visible`
  instead), and edits/deletes on placed component children add a
  library-divergence note to the receipt.
- **Inspect stackup, run Simbeor 2D impedance solves & edit Layer Stack Manager:**
  Use `get_layer_stack` for physical copper/dielectric layers, roughness,
  electrical settings, substacks, impedance profiles (with Simbeor RLGC,
  `ze_ohm`/`zo_ohm`/`z_common_ohm`, and `propagation_delay_ns_per_m`), drill/via
  pairs, xSignal pin-pairs, and optional Material Library / template catalogs.
  Use read-only **`evaluate_impedance`** to invoke Altium's live Simbeor 2D
  field solver (`forward`, `reverse_width`, `reverse_gap`, `stackup_overrides`
  for fab solder-mask/Dk corners, standalone `custom_stackup`, multi-layer /
  split-plane `batch_sweeps` up to 64 cross-sections for routed trace Z(x) and
  true delay/skew profiling, and `.sls` export). Use **`manage_layer_stack`**
  for non-modal Layer Stack Manager authoring (layers, substacks, profiles,
  `compute_impedance`, via spans & backdrills, exports, `load_stackup`) and
  native PNG cross-section / board-stackup diagrams (`action: "render_diagram"`,
  which returns an MCP `image/png` content block). Layer Stack Manager mutations
  sit outside `PCB:Undo`; preview with `dry_run: true` or export a `.stackup`
  backup first.
- **Find unions by `name`, not `union:N`:** Board primitive GUIDs survive Undo,
  save, and reopen, but Altium may renumber `union:N` indexes after Undo or
  reopen.
- **Inspect routing rules and skew before routing:** Call `get_routing_context`
  to read live differential pairs (P/N lengths, signed skew, and matching rule
  gaps/widths), per-net lengths, net classes, and enabled routing rules before
  placing traces.
- **Clean up or unroute traces with `route_assist`:** Use `route_assist`
  (`action`: `"unroute"`, `"gloss"`, or `"retrace"`) scoped to specific `nets`,
  `diff_pairs`, `components`, `object_ids`, or `use_current_selection: true`.
  Preview with `dry_run: true`; locked copper and pads are never touched.
- **Run `repour_polygons` after copper edits:** Call `repour_polygons` after
  adding, glossing, retracing, or moving traces, pads, vias, or polygons before
  running `run_drc`.
- **Flexible layer spellings:** Pass standard names (`TOP`, `BOTTOM`,
  `MID1`..`MID126`, `PLANE1`..`PLANE16`, `TOPOVERLAY`, `MULTILAYER`,
  `MECHANICAL1`..`MECHANICAL1024`), Altium display names (`"Top Layer"`,
  `"Mechanical 13"`), underscored names (`"TOP_OVERLAY"`), or custom board layer
  names.
- **Mechanical layers & Undo:** Drawing on a disabled mechanical layer enables
  it automatically outside Ctrl+Z Undo (noted in the receipt).

---

## Symbol & Footprint Libraries (`.SchLib` / `.PcbLib`) & STEP Models

- **Create or attach libraries live:** Use `create_document` (`kind: "schlib"`
  or `"pcblib"`) to create a new library in the project, or `add_document` to
  attach an existing `.SchLib` or `.PcbLib` on disk.
- **Installed file-based libraries:** Use `list_installed_libraries`,
  `manage_installed_libraries`, and `search_library_components` for `.SchLib`,
  `.PcbLib`, `.IntLib`, `.DbLib`, and `.SvnDbLib` libraries.
- **Altium 365 cloud libraries & workspace:** Check `get_session` first for
  `is_licensed`, `is_viewer_mode`, `a365_signed_in`, `workspace_connected`,
  `workspace_guid`, and `workspace_url`. When signed in, use
  `list_cloud_libraries`, `search_cloud_components` (paginated/filtered),
  `get_cloud_item` (revisions, links, where-used), `download_cloud_item`
  (export local `.SchLib`/`.PcbLib`/STEP/datasheets),
  `browse_cloud_workspace` (`folders`, `folder_items`, `lifecycles`,
  `templates`, `users`, `workspaces`), `list_managed_projects`,
  `manage_managed_project`, `get_vcs_status` (`status`, `history`, `diff`),
  `manage_a365_tasks` (lifecycle/part-request tasks, streams, approvals),
  `manage_cloud_lifecycle` (transitions, tags, metadata),
  `create_objects` (`source_kind: "cloud"` for placing A365 schematic
  components in one Undo step), `sync_cloud_components` (`check_status`,
  `update_revisions`), `manage_vcs` (`fetch`, `checkout_project`, `commit`,
  `push`, `lock`, `unlock`, `revert`), `create_cloud_component`
  (`release_library_silent`, `create_component`, `upsert_part_choices`),
  `manage_a365_releases` (`list_releases`, `get_release_readiness`), and
  `manage_activebom` (`get_health`, `add_alternate`, `add_custom_row`,
  `update_item`, `delete_item` — all mutations support `dry_run: true`) —
  never opens login or interactive VCS dialogs.
- **Source library lookup & `.IntLib` safety:** Use `resolve_component_source`
  (read-only) and `open_component_source` to locate or open the `.SchLib` or
  `.PcbLib` behind any placed part. Never open an `.IntLib` directly (it triggers
  a modal dialog); pass `extract_intlib_to` on `open_component_source` if you
  want to extract `.IntLib` sources silently.
- **Starter generic libraries:** Ready-to-place generic symbols
  (`libraries/symbols/`) and SMD footprints (`libraries/footprints/`) ship inside
  Agent Monkey so agents don't need to redraw basic passives or discretes.
- **Linking project-local footprints:** When adding a `footprint_link` on a
  schematic component for a project `.PcbLib`, pass the `.PcbLib` filename or
  path in `library` and the footprint name in `model_name`. Agent Monkey clears
  stale integrated/database library flags so Altium resolves the project
  `.PcbLib` cleanly.
- **3D STEP models (`body_3d`) in `.PcbLib` and `.PcbDoc`:** Pass an absolute
  path to a valid `ISO-10303-21` `.step`/`.stp` file in `step_file` on either
  `create_objects` or `update_objects` (validated up front so broken files never
  pop a modal dialog). On create, omit `location` when passing `points`; on
  query/update, `location` is the body's bounding-box center, and
  `expect.step_file` is the embedded filename (or `""` when converting an
  extruded body to STEP).
- **Unsaved libraries work right away:** You can place symbols from an open
  unsaved `.SchLib` or footprints from an open unsaved `.PcbLib` without saving
  first.

---

## Design Rules, DRC, Project Parameters & Variants

- **Headless Schematic-to-PCB ECO (`update_pcb`) & Component Linking (`link_components`):**
  - Save brand-new `.PrjPcb`/`.SchDoc`/`.PcbDoc` documents with
    `save_documents` before calling `update_pcb` — new in-memory documents that
    have never been written to disk are refused with `409 unsaved_document`.
  - Always preview first with `update_pcb(dry_run: true)` (rooms default off
    via `include_rooms: false`, and `auto_link_by_designator: true` cannot be
    combined with `dry_run: true`). `update_pcb` requires Altium Designer 25+
    (AD 24.10 returns `501 unsupported_altium_version`).
  - Whenever `compare_sch_pcb` reports `unlinked_on_pcb` (blank
    `SourceUniqueId` on existing board parts), run `link_components` (works on
    AD 24.10–26.12 in one `Ctrl+Z` Undo step) before `update_pcb` so ECO
    updates those parts in place instead of removing/re-adding them.
- Use **`manage_design_rules`** (`list`, `create`, `update`, `delete`,
  `reorder`, `export_rul`, `import_rul`) to inspect or edit all 69 PCB rule
  kinds without modal dialogs — including priorities, per-layer `WIDTH` /
  `DIFFERENTIAL_PAIRS_ROUTING` values and impedance profiles, `CLEARANCE`
  object matrices, `ROUTING_VIA_STYLE`, pour/mask/DFM/length-matching
  `settings`, universal `raw_parameters`, and modal-free UTF-8 `|KEY=VALUE|`
  rule bundles (not Altium GUI binary `.RUL`). Altium `PCB:Undo` does not revert
  `IPCB_Rule` changes — preview with `dry_run: true` or snapshot with
  `export_rul` before bulk edits, or close without saving to discard.
- Use **`manage_pcb_classes`** to create or edit PCB Net Classes, Component
  Classes, Differential Pair Classes, Layer/Pad/Polygon Classes, and PCB
  Differential Pairs before scoping design rules to them.
- Use **`manage_drc_options`** to inspect or toggle which rule kinds run
  during Online DRC vs. Batch DRC (also outside Altium `PCB:Undo`).
- Use **`run_drc`** and **`get_unrouted`** for non-modal checks after
  `repour_polygons`.
- Use **`manage_project_parameters`** for `.PrjPcb` parameters,
  **`manage_project_variants`** for assembly variants (`FITTED`,
  `NOT_FITTED` / `DNP`, `ALTERNATE`, and parameter overrides), and
  **`manage_comments`** for Altium 365 collaboration review threads.

---

## Multi-Board Systems (`.PrjMbd`, `.MbsDoc`, `.MbaDoc`)

- **Prefer headless `x3` before opening heavy Multi-Board projects:** When
  `get_session.companion_tools.x3.available` is true, run
  `x3 inspect projects`, `x3 compile <project.PrjMbd>`,
  `x3 inspect system-nets <project.PrjMbd> --json`, and
  `x3 inspect mba <file.MbaDoc|project.PrjMbd> --json` on saved files to inspect
  system netlists, 3D poses/mates, and uncached `.xbf`/`.c3d` STEP cache health
  without stalling Altium's UI.
- Open `.PrjMbd` projects via `open_project` (runs a fast off-UI ZIP
  central-directory check and emits `warnings[]` when referenced `.MbaDoc`
  files are large or have heavy uncached STEP payloads) and list documents via
  `list_project_documents` (`.MbsDoc` reports `SdDoc`; `.MbaDoc` reports
  `MultiBoardAssembly`). `focus_project` never opens `.MbaDoc` or `.IntLib`,
  and `review_live_design` / `get_netlist` reject `.PrjMbd` to prevent
  accidental `.MbaDoc` compiles.
- Use **`get_multiboard_system`** (optionally with `open_report: true`) to
  compile only the live `.MbsDoc` (never `.MbaDoc`), compute the cross-board
  Union-Find system netlist, flag per-board net alias mismatches and C0
  repeated-board warnings, and run System ERC.
- Use **`refactor_net`** (defaults to `dry_run: true`) to rename nets safely
  across `net_label`, `port`, `sheet_entry`, `off_sheet_connector`,
  `power_port`, `harness_entry`, and hidden pin net names — stopping on C0
  shared-board fanout or target-net collisions unless explicitly allowed.
- `.MbaDoc` `part` coordinates (`x`, `y`, `z`) are always in **millimetres
  (`mm`)** and rotations (`rotation_x`, `rotation_y`, `rotation_z`) are in
  degrees. Use **`manage_multiboard_assembly`** (only on an already-open
  `.MbaDoc`; closed assemblies return `409 mba_not_open`) for
  `update_all_parts`, `update_part`, `export_step`, and `measure_clearance`
  (bounded by a 30-second UI-thread budget returning `truncated: true` if
  exceeded).
- Use **`get_harness`** on open Harness Wiring Diagrams (`.HarDoc`) and Layout
  Drawings (`.LdrDoc`) to inspect connectors, wires, cables, splices, and
  bundles.

---

## Visual Inspection, Embedded WebView Reports & Messages Panel

- **`capture_view` & `manage_layer_stack` (`render_diagram`):** Both return
  native MCP `image/png` content blocks plus compact metadata without grabbing
  your desktop (`capture_view` for live schematic/PCB/library/assembly views;
  `manage_layer_stack(action: "render_diagram")` for transmission-line
  cross-sections and board-stackup diagrams).
- **`open_report` (built-in interactive reports):** Generates a Monkey Kit HTML
  report (`template`: `"design_review"`, `"multiboard_system"`, or `"custom"`)
  with KPI cards, severity filters, attached `capture_view` screenshots, and
  **live Altium cross-probe buttons** (`show_objects`, `show_designator`,
  `show_designators`, `show_pin`, `show_net`, `show_library_item`,
  `focus_project`, `open_document`). Master Bearer tokens are never written into
  report HTML; a per-view probe nonce is injected only when served.
- **Clickable live links & resilient Agent Terminal sessions:** Plain
  designators (`R2`, `U14`), component + pin/pad (`U14.12`, `J3-4`), Altium
  documents (`Power.SchDoc`, `Board.PcbDoc`), projects (`Board.PrjPcb`), local
  report links (`http://127.0.0.1:8770/views/...` or
  `.agent_monkey/reports/*.html`), and explicit `altium://` links
  (`altium://sch/R2`, `altium://pcb/R2`, `altium://refs/U1,C1,C2`,
  `altium://pin/U14/12`, `altium://net/NET_NAME`, `altium://doc/Power.SchDoc`,
  `altium://project/Board.PrjPcb`, `altium://symbol/Parts.SchLib/Part`,
  `altium://footprint/Parts.PcbLib/Footprint`) all jump straight into Altium
  when clicked. Terminal tabs auto-reconnect with delta replay across sleep/wake
  or layout changes, and detached sessions can be restored with **Reattach**.
- **`open_webview` (freeform HTML) & interactive forms:** Serves any local
  `.html` file (plus sibling CSS/JS/images) or inline HTML on
  `http://127.0.0.1:8770/views/<token>/...` inside Altium's center-pane WebView
  tab. To match the Altium Monkey doc theme (Amber phosphor / Light paper +
  Altium Stroke fonts), link `/docs/assets/altium-monkey-theme.css` and
  `/docs/assets/fonts/altium-monkey-stroke-fonts.css` and style with the
  `--mk-*` CSS tokens (`var(--mk-bg)`, `var(--mk-panel)`, `var(--mk-text)`,
  `var(--mk-accent)`, `var(--mk-border)`, `<html data-theme="amber">` or
  `"light"`) instead of hardcoding generic colors. For PCB/SI SVG trace maps,
  draw the full `board_outline`, component outlines/designators, copper
  plane/moat polygons, and scale bar, and include mouse-wheel zoom + drag pan +
  `Fit` controls plus toggleable impedance/plane/label overlays wired to
  `window.agentMonkey.probe(...)`. Every page also receives
  `window.agentMonkey.probe(req)` and
  `window.agentMonkey.submit(payload, eventName)` (authenticated by a per-view
  `X-View-Nonce`); read user submissions off Altium's UI thread with
  `get_webview_responses(view_token, since_sequence, wait_ms)`.
- **Project-local `.agent_monkey/reports/` storage:** Passing `project_path`
  (with `save_to_project: true`, the default) saves reports under
  `<project_dir>/.agent_monkey/reports/` and writes
  `<project_dir>/.agent_monkey/.gitignore` (`*`). Saved reports appear in the
  panel's dedicated **Reports** tab with one-click **Open**, **Reports Folder**,
  and **Refresh** buttons.
- **`post_message` & Messages tab:** The panel's **Messages** tab streams live
  MCP/API activity and lets agents post status cards, warnings, or clickable
  **Open Report** / **Show in Altium** buttons.

---

## Pairing Live Agent Monkey API with Public `altium-monkey` Python (`uv`)

Combine **both** tools depending on the job. Installing **`uv`** to run the
public **`altium-monkey`** Python package (`uvx` / `uv run --with altium-monkey
...`) is great whenever a task is faster offline:

| Task | Best Tool | Why |
| --- | --- | --- |
| Interactive edits, wiring, placement, pin/pad/3D STEP edits, live ERC/DRC, OutJob runs (`create_outjob` / `run_outjob`), visual capture, selection, WebView reports | **Agent Monkey (Live MCP/HTTP API)** | Instant visual feedback in Altium, `Ctrl+Z` Undo, live netlist/ERC/DRC, silent OutJob generation, and zero file-format risk. |
| **Anything not supported by live MCP/API tools**, **custom BOM scripts**, cost/sourcing rollups, variant diffs, **custom engineering reports**, offline bulk library generation, batch migrations, CI checks | **Public `altium-monkey` Python via `uv`** | Direct Python access to schematic/PCB/library/project files handles unsupported operations, custom BOM processing, specialized reports, and high-volume file work cleanly—never write Altium `.pas` (DelphiScript) scripts if it can be avoided. |
| **Fast headless PCB DRC, timing, impedance & Multi-Board inspection** on saved files (`x3 drc`, `x3 timing`, `x3 impedance`, `x3 compile`, `x3 inspect`) | **Optional `x3` CLI** (see `get_session.companion_tools.x3` and [`x3` Companion CLI Guide](x3-cli.md)) | Run `x3 drc <board.PcbDoc> --velocity-source field-solver --rules ... --json`, `x3 timing <board.PcbDoc> --json`, and `x3 impedance <board.PcbDoc> --json` (profile audit) or `--net NET \| --diff-pair PAIR \| --point X,Y --layer L [--sweep-freq ...] [--svg out.svg] --json` (local Z0(s)/antipad-void slicing, routed-trace parasitic C in pF) on saved boards, plus headless `x3 inspect projects`, `x3 compile <project.PrjMbd>`, `x3 inspect system-nets <project.PrjMbd> --json`, and `x3 inspect mba <file.MbaDoc\|project.PrjMbd> --json` for Multi-Board systems without stalling Altium's UI; use live `run_drc`/`evaluate_impedance`/`get_multiboard_system` for unsaved edits (never run `--back-annotate-vias` onto an open `.PcbDoc`). Optional download: [Altium Monkey Releases](https://github.com/wavenumber-eng/altium_monkey/releases). |

- **Recommended `uv` workflow:** Run `uv run --with altium-monkey python
  <script.py>` to read saved `.SchDoc` / `.PcbDoc` / `.PrjPcb` files, compute
  custom BOMs or tables, write HTML to
  `<project_dir>/.agent_monkey/reports/<name>.html`, and display it inside
  Altium with **`open_webview`** (or pass structured findings to
  **`open_report`** for live Altium cross-probe buttons).
- **Programmatic OutJobs:** Use **`create_outjob`** (presets: `fab_pack`,
  `fabrication`, `assembly`, `documentation`) and **`run_outjob`** whenever you
  need Altium's native Gerber, NC Drill, ODB++, IPC-2581, Pick & Place, STEP, or
  PDF outputs without popping viewers or dirtying tracked `.OutJob` files.

> **Important Concurrency Rule:** Never edit an open Altium document on disk
> with an offline Python script while editing it in Altium — close the document
> in Altium first (or generate a new file on disk and attach it with
> `add_document`) to avoid Altium's blocking *"File modified outside editor"*
> dialog. Read-only Python inspection of saved files is always safe (save open
> docs with `save_documents` first if the script needs your latest edits).

---

## Safety, Concurrency & Error Handling

- **Clean project & document lifecycle:** Use `list_projects` (`is_modified`,
  `needs_compile`, `open_document_count`, `modified_document_count`),
  `list_project_documents` (`project_modified`), and `get_session`
  (`workspace_path`, `free_document_count`, `free_document_paths`) to track
  dirty state. Use `compile_project` to compile headlessly without popping the
  Messages panel, `open_document` to open/focus documents safely (never opens
  `.IntLib`, guards closed `.MbaDoc`), `save_documents(all_open: true)` to save
  all modified open projects and Free Documents, `remove_document` to detach a
  document without leaking Free Documents or deleting files on disk, and
  `close_documents` / `close_project` (`unsaved_changes: "refuse" | "save" |
  "discard"`, `dry_run: true`) to close tabs or projects without modal prompts.
- **Multi-instance awareness:** When running multiple Altium Designer installs
  on different ports, call `get_session` to confirm `instance_id`,
  `host_version`, `process_id`, `port`, and detected `ui_theme`.
- **Safe Altium Preferences (`get_preferences` / `update_preferences`):**
  Inspect preferences by `scope` (`summary`, `servers`, `server`, `internal`,
  `typed`) and update safely with `dry_run`, atomic `expect`, automatic
  `backup_path`, `previous_values` rollback, and secret denylist protection.
- **Query before editing:** Always read current values with `query_objects` so
  `update_objects` `expect` checks match live state.
- **Dry-run complex batches:** Pass `dry_run: true` to validate everything
  before changing Altium memory (including `update_pcb` and `link_components`).
- **No silent saves & Undo exceptions:** Agent Monkey marks documents modified
  in memory and leaves saving to you. Most object edits group into one `Ctrl+Z`
  Undo step; actions outside Altium's Undo stack (`manage_design_rules`,
  `manage_drc_options`, `manage_layer_stack`, `sync_cloud_components`,
  `manage_vcs`, `manage_activebom`, renaming a board union, auto-enabling a
  mechanical layer, `create_document`, `add_document`) are flagged in receipt
  notes (while `create_objects` cloud component placement is grouped into one
  `Ctrl+Z` Undo step).
- **Handle `503 altium_busy`:** When Altium has a modal dialog open, queued
  requests fail right away with `503 altium_busy` — ask the engineer to close
  the dialog and retry.
