# Co-Design API Architecture

Agent Monkey is built around a **compact Object API** (`query_objects`,
`create_objects`, `update_objects`, `delete_objects`, `get_selection`,
`show_objects`) paired with focused tools for verification, libraries,
manufacturing outputs, multi-board systems, and visual reports. Keeping design
edits on one shared set of verbs lets AI agents spend their context on
engineering decisions instead of memorizing dozens of single-purpose commands.

## Tool Overview

| Area | Tools | What It Covers |
| --- | --- | --- |
| Session, Projects, Preferences & Collaboration | `get_session`, `get_preferences`, `update_preferences`, `get_project_summary`, `list_projects`, `open_project`, `focus_project`, `close_project`, `list_project_documents`, `create_project`, `create_document`, `add_document`, `remove_document`, `open_document`, `close_documents`, `save_documents`, `manage_comments` | Inspect the live session (license, A365 status, UI theme, port, workspace & Free Documents), read/update Altium preferences and Advanced Settings, get quick project summaries, create/open/focus/close projects and open/create/add/remove/close/save documents non-modally, and work with A365 comments. |
| Unified Design Objects | `query_objects`, `create_objects`, `update_objects`, `delete_objects`, `get_selection`, `show_objects`, `annotate_schematics`, `repour_polygons`, `route_assist` | Read, create, edit, delete, inspect selection, and highlight/zoom across `.SchDoc`, `.PcbDoc`, `.SchLib`, `.PcbLib`, `.MbsDoc` (read-only), and `.MbaDoc`, plus schematic annotation, polygon repouring, and non-modal PCB routing assist (`unroute`, `gloss`, `retrace`). |
| Libraries, A365 Cloud & Source Lookup | `list_installed_libraries`, `manage_installed_libraries`, `search_library_components`, `list_cloud_libraries`, `search_cloud_components`, `get_cloud_item`, `download_cloud_item`, `browse_cloud_workspace`, `list_managed_projects`, `manage_managed_project`, `get_vcs_status`, `manage_a365_tasks`, `manage_cloud_lifecycle`, `sync_cloud_components`, `manage_vcs`, `create_cloud_component`, `resolve_component_source`, `open_component_source` | List, manage, and search file-based libraries, inspect/download/browse/author connected Altium 365 vaults and cloud components, list and administer managed projects, inspect and mutate Cloud/Git/SVN VCS state, manage A365 tasks, cloud lifecycle/tags/metadata, and schematic cloud revision sync non-modally, and locate or open the source library behind any placed part. |
| Verification, ECO, Stackup, Impedance, BOM, Rules & Variants | `compile_project`, `review_live_design`, `get_netlist`, `compare_sch_pcb`, `update_pcb`, `link_components`, `get_layer_stack`, `evaluate_impedance`, `manage_layer_stack`, `get_routing_context`, `get_bom`, `manage_activebom`, `manage_a365_releases`, `manage_design_rules`, `manage_pcb_classes`, `manage_drc_options`, `run_drc`, `get_unrouted`, `manage_project_parameters`, `manage_project_variants` | Compile live projects headlessly for counts/ERC/netlists, run non-modal Schematic-to-PCB ECO diff (`compare_sch_pcb`), modal-free headless Schematic-to-PCB ECO (`update_pcb`), and component linking (`link_components`), inspect physical layer stacks/roughness/impedance/drill pairs/xSignals, run Altium's live Simbeor 2D field solver (`evaluate_impedance` — forward, reverse, overrides, custom stackups, multi-layer batch sweeps, `.sls` export), author layer stacks (including A365 cloud stackup templates), impedance profiles, via spans, exports, and PNG cross-section diagrams (`manage_layer_stack`), inspect live PCB routing context, pull and manage ActiveBOM supply-chain data (`get_bom`, `manage_activebom`), inspect A365 release history & readiness (`manage_a365_releases`), read/edit PCB design rules, manage PCB classes and differential pairs, configure Online/Batch DRC toggles, run rule-scoped DRC, check airwires, and manage project parameters and variants. |
| OutJobs & Manufacturing Outputs | `create_outjob`, `run_outjob` | Generate clean `.OutJob` files and run them silently into a target folder without opening external viewers. |
| Multi-Board Systems, Harness & Net Refactoring | `get_multiboard_system`, `refactor_net`, `manage_multiboard_assembly`, `get_harness` | Compute cross-board `.PrjMbd`/`.MbsDoc` system netlists and shared-board checks, rename nets across sheets/boards, sync/export/measure 3D `.MbaDoc` assemblies, and inspect `.HarDoc`/`.LdrDoc` harnesses. |
| Visual Capture, Interactive WebView Reports & Panel | `capture_view`, `open_report`, `open_webview`, `get_webview_responses`, `post_message`, `get_agent_guide` | Capture document PNGs, show interactive HTML reports and forms inside Altium with live cross-probing, post Messages panel cards, and fetch topic-focused agent guides. |

## Why One Object API Instead of Per-Primitive Verbs

Every document kind follows the same rules:

- **One way to query:** `query_objects` filters any document by `kinds`, `ids`,
  `parents`, `layers`, `nets`, `unions`, `area`, and `text`. Every response
  starts with a `document` frame (`path`, `kind`, `units`, `origin`, `extent`,
  `snap_grid`) followed by flat object records.
- **One way to edit:** `create_objects`, `update_objects`, and `delete_objects`
  validate the entire call up front, support `dry_run: true`, require a
  stale-edit check (`expect` matching live values on every `update_objects`
  change), and group all changes into a **single Ctrl+Z Undo step**.
- **Parent + children in one call (`@ref`):** A single `create_objects` call can
  create a parent (`symbol`, `footprint`, `component`, `union`, `sheet_symbol`)
  with `"ref": "u1"` and attach its children (`pin`, `pad`, `line`, `rectangle`,
  `body_3d`, `parameter`, `footprint_link`, etc.) via `"parent": "@u1"` or
  `"union": "@u1"`.

## Standard Names, Layers & Units

Agent Monkey uses the same layer names, enum spellings, coordinate rules, and
hex colors as the offline `altium-monkey` Python package, so scripts and agents
share one naming scheme everywhere.

| Domain | Standard Output Value | Accepted Input Spellings |
| --- | --- | --- |
| Copper layers | `TOP`, `BOTTOM`, `MID1`..`MID126`, `PLANE1`..`PLANE16` | Case/punctuation-insensitive names (`Top Layer`, `Mid Layer 3`, `mid_3`, `Internal Plane 2`) or custom board layer names |
| Mechanical layers | `MECHANICAL1`..`MECHANICAL1024` | `Mechanical 13`, `mechanical_13`, `MECHANICAL13`, or custom board layer name |
| Standard board layers | `TOPOVERLAY`, `BOTTOMOVERLAY`, `TOPPASTE`, `BOTTOMPASTE`, `TOPSOLDER`, `BOTTOMSOLDER`, `KEEPOUT`, `MULTILAYER`, `DRILLGUIDE`, `DRILLDRAWING`, `CONNECT` | Standard Altium display names, underscored forms (`TOP_OVERLAY`), or standard tokens |
| Pad shape (`shape`) | `CIRCLE`, `RECTANGLE`, `OCTAGONAL`, `ROUNDED_RECTANGLE`, `CUSTOM` | Standard names or Altium enum spellings (`eRounded`, `eRoundRectShape`, etc.) |
| PCB region kind (`region_kind`) | `COPPER`, `BOARD_CUTOUT`, `POLYGON_CUTOUT`, `DASHED_OUTLINE`, `CAVITY_DEFINITION` | Standard names; keepout mode is set separately with `is_keepout: boolean` |
| Mechanical layer kind (`mechanical_kind`) | `ASSEMBLY_TOP`, `ASSEMBLY_BOTTOM`, `BODY_3D_TOP`, `BODY_3D_BOTTOM`, `COURTYARD_TOP`, `COURTYARD_BOTTOM`, `VCUT`, `BOARD_SHAPE`, ... (`""` for undefined) | Standard names |
| Schematic pin electrical type (`electrical_type`) | `INPUT`, `IO`, `OUTPUT`, `OPEN_COLLECTOR`, `PASSIVE`, `HIZ`, `OPEN_EMITTER`, `POWER` | Standard names |
| Colors (`color`, `area_color`) | `#RRGGBB` uppercase hex (e.g. `#FF0000`) | `#RRGGBB` hex (converted internally to Altium's `0x00BBGGRR`) |
| Lengths & coordinates | `mil` (default), `mm`, or `nm` | Exact conversion to Altium's 10,000 coords/mil integer grid (`2.54 nm` resolution) |

### Schematic Pin Coordinates & Hotspots

In Altium Designer, a schematic pin's `location` is its **symbol-body end**
(where the pin meets the component outline). The electrical wire-connection
point (`hotspot`) extends outward from `location` by `length` along `rotation`:

- `0°`: `(location.x + length, location.y)`
- `90°`: `(location.x, location.y + length)`
- `180°`: `(location.x - length, location.y)`
- `270°`: `(location.x, location.y - length)`

`query_objects` reports `location`, `hotspot`, `length`, and `electrical_type`
on every schematic pin so agents can wire straight to `hotspot` without guessing
direction signs.

### Schematic-to-PCB Cross-Probing & Headless ECO

Every PCB `component` reports:

- `id`: stable PCB object GUID (`{XXXXXXXX-XXXX-...}`)
- `unique_id`: PCB component unique ID
- `source_unique_id`: originating schematic component `UniqueId`
- `source_hierarchical_path`: schematic sheet hierarchy path for multi-channel designs
- `source_component_library`, `source_lib_reference`, `source_footprint_library`,
  and `description`: ECO source metadata recorded from the schematic/footprint
  libraries

To synchronize schematics to a PCB without modal dialogs, `update_pcb` drives
Altium's native WorkspaceManager ECO pipeline headlessly on Altium Designer 25+
(with `dry_run: true` validation and per-modification receipts), while
`link_components` links existing PCB components to compiled schematic UniqueIDs
in a single `Ctrl+Z` Undo step across Altium Designer 24.10–26.12.

## Build Parts Directly on the Sheet or Board

In Altium Designer, a placed schematic component on a `.SchDoc` holds the same
child primitives as a symbol in a `.SchLib`, and a placed board component on a
`.PcbDoc` holds the same child primitives as a footprint in a `.PcbLib`.

Agent Monkey supports **both** workflows:

1. **Library-backed placement:** Create or edit symbols in `.SchLib` and
   footprints in `.PcbLib`, attach libraries to the project with `add_document`,
   and place parts onto `.SchDoc` or `.PcbDoc`.
2. **Direct on-sheet / on-board build & in-place child editing:** Build a
   component with its pins, body graphics, parameters, and footprint link
   directly on a `.SchDoc` (or a footprint's pads, silkscreen, and 3D bodies
   directly on a `.PcbDoc`) in one `@ref`-linked `create_objects` call. You can
   also update, add, or delete child pins/body shapes on placed schematic
   components and child pads, silkscreen, copper, or `body_3d` (`location` and
   `step_file`) primitives on placed PCB components directly in place without
   round-tripping through a library (creating PCB component children takes
   component-relative coordinates, while `query_objects` and `update_objects`
   use board coordinates; edits to library-linked children flag library
   divergence in receipt `notes`).

Components built directly on a sheet carry `source_library: "*"` so engineers
can immediately tell they were created locally and promote them to a `.SchLib`
later if needed.

### Starter Generic Libraries

Agent Monkey includes a bundled starter set of generic schematic symbols
(passives, diodes/LEDs, BJTs, MOSFETs, op-amps, fuses, switches, test points)
and standard SMD footprints (`0402`, `0603`, `0805`, `1206`, `SOT-23`, `SMB`,
`SOIC`, etc.) so agents can place common parts right away instead of drawing
basic passives from scratch.

## Document Lifecycle, Save Policy & Threading

- **No silent saves:** Agent Monkey edits Altium's live in-memory documents and
  marks them modified (`document_modified: true`), leaving saves to you (or an
  explicit `save_documents` call — including `all_open: true` for all modified
  open projects and Free Documents).
- **Non-modal close & detach policies:** `close_project`, `close_documents`, and
  `remove_document` never pop *"Save changes?"* prompts. They default to
  `unsaved_changes: "refuse"` (`409 unsaved_documents` listing dirty paths) and
  require explicit `"save"` or `"discard"` when unsaved edits exist.
  `remove_document` closes the tab before detaching (`close_if_open: true`) so
  documents never leak into Free Documents, and never deletes files on disk.
- **Avoid disk-reload conflicts:** If an offline Python script modifies a file
  on disk, close it first with `close_documents` (or `close_project`) before
  writing on disk, then reopen with `open_document` or `open_project`.
- **One-at-a-time UI queue:** Every Altium SDK call runs on Altium's WPF UI
  thread through a single queue with a modal-dialog check (`503 altium_busy`
  when a modal dialog is open).

## Visual Capture Contract (`capture_view` & `manage_layer_stack`)

`capture_view` and `manage_layer_stack` (`action: "render_diagram"`) return
**native MCP `image` content blocks** (`type: "image"`, `mimeType: "image/png"`,
base64 PNG data) paired with compact JSON metadata (omitting `image_base64`
from `structuredContent` to avoid duplicate payloads). Over HTTP
(`/api/v1/ops/capture_view` and `/api/v1/ops/manage_layer_stack`), they return
the full JSON metadata plus optional inline `image_base64` and/or an atomically
written `output_path` PNG file.

## Contract Size Budget

Agent Monkey compiles `contracts/main.tsp` into OpenAPI 3.0, embedded MCP tool
schemas (`tools.json`), and embedded Draft 2020-12 JSON Schemas validated at
runtime by `AgentMonkey.Core`:

- Shared models (`ProjectSummary`, `Point`, `Rect`, `DocumentFrame`,
  `DesignObject`, `ReviewNetItem`) are emitted once under `$defs` in
  `tools.json` instead of being repeated per operation.
- **Embedded `tools.json` budget:** `<= 480 KB` (checked by unit tests in
  `AgentMonkey.Core.Tests`).
