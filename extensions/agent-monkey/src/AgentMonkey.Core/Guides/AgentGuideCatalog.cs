using System;
using System.Collections.Generic;
using System.Linq;

namespace AgentMonkey.Core.Guides;

/// <summary>
/// Curated, area-organized Altium Designer co-design tips, traps, and workflow
/// guidance returned by <c>get_agent_guide</c> and mirrored in the Monkey Kit docs.
/// </summary>
public static class AgentGuideCatalog
{
    public sealed record Section(string Topic, string Title, IReadOnlyList<string> Tips);

    private static readonly IReadOnlyList<Section> AllSections = new[]
    {
        new Section(
            "schematic",
            "Schematic Authoring & Direct In-Sheet Synthesis",
            new[]
            {
                "Direct in-sheet synthesis needs no .SchLib: create a component with ref (e.g. \"u1\") and attach child rectangle/body graphics, pins, parameters, and footprint_link via parent: \"@u1\" in one create_objects call (child coordinates on .SchDoc are sheet coordinates).",
                "In-place schematic symbol edits: update_objects and delete_objects can edit placed components (including locked, pins_moveable, component_kind, display_mode, part, lib_reference), child pins (including IEEE symbols symbol_inner/symbol_outer/symbol_inner_edge/symbol_outer_edge — omit/\"NONE\"/\"\" in expect when unset), child body graphics, footprint_link, and text_frame objects directly. Locked objects can be unlocked in the same update_objects batch (set: { locked: false }); editing or deleting child geometry on a library-linked component flags library divergence in receipt notes.",
                "Body-before-pins Z-order trap: filled body shapes (rectangle, rounded_rectangle, polygon, ellipse) must sit behind pins so they never cover pin names. Agent Monkey auto-orders body shapes before pins in a batch AND calls SendObjectToBack when adding body shapes to existing components.",
                "Wire to pin hotspot, NOT pin location: in Altium, pin.location is where the pin meets the symbol body; pin.hotspot is the electrical wire-connection tip (offset outward by length along rotation 0/90/180/270).",
                "Single-part synthesized components own children on Part 1 (part_count >= 1, default part: 1). Multi-part components (part_count > 1) default omitted part to 0 (shared graphics) and use part: 1..N for per-part pins. You can switch a placed component's active sub-part (part) or graphical display_mode via update_objects.",
                "Schematic cleaning & presentation: update_objects supports font_name, font_size, font_bold, font_italic, and font_underline on text, note, text_frame, parameter (plus color/rotation/justification/autoposition), net_label, port, power_port, sheet_entry, and harness_entry, plus designator_font_* and comment_font_* on components. On pins (.SchDoc & .SchLib), update name_font_*/name_color, designator_font_*/designator_color, defined_functions, and selected_functions (MCU/FPGA alternate pin functions).",
                "All 11 Altium power_port styles are supported: BAR, CIRCLE, ARROW, WAVE, GND_POWER (alias POWER_GROUND), GND_SIGNAL (alias SIGNAL_GROUND), GND_EARTH (alias EARTH_GROUND/EARTH), GOST_ARROW, GOST_BAR, GOST_GND_POWER, GOST_GND_EARTH.",
                "Renaming net identifiers on a single sheet: query_objects(filter: { nets: [\"OLD_NET\"] }) finds net_label, port, sheet_entry, off_sheet_connector, power_port, and harness_entry objects; update_objects accepts either \"name\" or \"text\" on all six kinds (synchronizing both Name and Text on ports, sheet entries, and harness entries inside one Ctrl+Z Undo step). For project-wide or multi-board renames, use refactor_net.",
                "Raw schematic wires do not carry net names until compiled — use get_netlist or review_live_design to inspect electrical connectivity.",
                "Sheet-level title block and custom parameters live on the sheet with parent: \"\". Component/pin/sheet_symbol parameters pass their owner's id or @ref as parent.",
                "Multi-part component parameters, comment, and description must be updated across all parts of that component on the same sheet in one call.",
            }),
        new Section(
            "pcb",
            "PCB Layout, Routing, Polygons & Stackup",
            new[]
            {
                "Board coordinates are measured from the board's user origin (matching Altium's rulers/status bar), not the sheet corner.",
                "Component-relative create vs board-absolute update: when creating child primitives (pad, track, arc, text, fill, region, body_3d) with parent: \"@ref\" or parent: \"<existing_component_id>\", pass coordinates relative to the component's location (body_3d also auto-rotates/flips to match the component). query_objects and update_objects always use board coordinates measured from the user origin.",
                "In-place PCB component child edits & locking: update_objects and delete_objects work directly on placed component children (pad size/shape/corner_radius/mask expansion/tenting/net, track/arc/text/fill/region, and body_3d location/rotation_x/rotation_y/rotation_z/points/color/step_file replacement) in one Ctrl+Z Undo step. Built-in designator/comment texts cannot be deleted (toggle designator_visible/comment_visible instead). primitives_locked is Altium's UI flag and does not block API edits; locked: true on a primitive or parent component blocks edits until unlocked (unlockable in the same update_objects batch). Edits/deletes on placed component children add a library-divergence note to the receipt. On create_objects, PCB component items also accept parameters, pad_nets (applied after inline child pads with automatic net creation/refresh), description, source_unique_id, source_hierarchical_path, source_component_library, source_lib_reference, and source_footprint_library.",
                "Locate board unions by name, not union:N id: primitive GUIDs survive Undo, save, and reopen, but Altium can renumber union indexes after Undo or reopen.",
                "Call get_routing_context before routing or tuning to read live differential pairs (P/N lengths, signed skew, and matching rule widths/gaps), per-net routed/signal/Manhattan lengths, net classes, unrouted counts, and enabled routing rules.",
                "Use route_assist (action: \"unroute\", \"gloss\", or \"retrace\") scoped to nets, diff_pairs, components, object_ids, or use_current_selection: true to unroute or run Altium's native non-modal Gloss and Retrace on unlocked free tracks/arcs. Always preview with dry_run: true when unsure; locked objects and pads are never modified.",
                "Call repour_polygons explicitly after adding, glossing, retracing, or moving copper, vias, or polygons before running run_drc.",
                "Layer tokens accept canonical names (TOP, BOTTOM, MID1..126, PLANE1..16, TOPOVERLAY, MULTILAYER, MECHANICAL1..1024), Altium display names (\"Top Layer\", \"Mechanical 13\"), underscored spellings (\"TOP_OVERLAY\"), or custom board layer names.",
                "Drawing on a disabled mechanical layer automatically enables it (outside Ctrl+Z Undo; flagged in receipt notes).",
                "Edit board outline via kind: \"board_outline\" and cutouts/keepouts via kind: \"region\" with region_kind (COPPER, BOARD_CUTOUT, POLYGON_CUTOUT, DASHED_OUTLINE, CAVITY_DEFINITION) plus orthogonal is_keepout: true/false.",
                "Controlled impedance & 2D field solvers: read full stackups, roughness, electrical settings, substacks, profiles, drill pairs, and material/template catalogs with get_layer_stack; run read-only live in-process Simbeor solves with evaluate_impedance (forward, reverse_width, reverse_gap, stackup_overrides for fab solder-mask/Dk corners, standalone custom_stackup, multi-layer/split-plane batch_sweeps up to 64 cross-sections for routed trace Z(x) & true propagation delay/skew profiling, and .sls export); and author stackups, profiles, via spans/backdrills, exports, or native MCP image/png cross-section diagrams with manage_layer_stack (action: \"render_diagram\"). When get_session.companion_tools.x3.available is true, you can also run offline `x3 impedance` on saved .PcbDoc files for board profile audits, `--net`/`--diff-pair`/`--point X,Y --layer L` cross-section slicing (local width, gap, coplanar pours, antipad voids, routed-trace parasitic C in pF, `--sweep-freq`, and `--svg`).",
            }),
        new Section(
            "libraries",
            "Symbol Libraries (.SchLib), Footprint Libraries (.PcbLib) & STEP Models",
            new[]
            {
                "Use create_document with kind: \"schlib\" or \"pcblib\" to create a new library attached to the open project, or add_document to attach an existing library on disk.",
                "Use list_installed_libraries, manage_installed_libraries, and search_library_components for stock file-based libraries (.SchLib, .PcbLib, .IntLib, .DbLib, .SvnDbLib) non-modally.",
                "Call get_session to check is_licensed, is_viewer_mode, a365_signed_in, workspace_connected, workspace_guid, and workspace_url non-modally; when signed in to A365, use list_cloud_libraries, search_cloud_components, get_cloud_item (full revision/links/where-used), download_cloud_item (export local .SchLib/.PcbLib/STEP/datasheet files), browse_cloud_workspace (folders/folder_items/lifecycles/templates/users/workspaces), list_managed_projects/manage_managed_project, get_vcs_status/manage_vcs (status/history/diff/fetch/checkout_project/commit/push/lock/unlock/revert), manage_a365_tasks, manage_cloud_lifecycle, create_objects (source_kind: \"cloud\"), sync_cloud_components, create_cloud_component (release_library_silent/create_component/upsert_part_choices), manage_a365_releases (list_releases/get_release_readiness), and manage_activebom (get_health/add_alternate/add_custom_row/update_item/delete_item) — all strictly non-modal with dry_run support on mutations.",
                "Use resolve_component_source and open_component_source to locate/open the source .SchLib/.PcbLib for any placed component (never opens .IntLib modally; pass extract_intlib_to only when explicit extraction is desired).",
                "Agent Monkey ships hygiene-clean starter generic symbols (libraries/symbols/) and SMD footprints (libraries/footprints/) so you can place standard passives/discretes immediately without drawing them from scratch.",
                "Footprint linking nuance: when linking a schematic component to a project-local .PcbLib via footprint_link, pass the .PcbLib filename or path in library with model_name matching the footprint name. Agent Monkey sets IntegratedModel=false, DatabaseModel=false, UseComponentLibrary=false and stores the filename in AddDataFileLink so Altium resolves the project library cleanly.",
                "3D STEP bodies (body_3d) on .PcbLib and .PcbDoc: pass an absolute ISO-10303-21 .step/.stp path in step_file on create_objects or update_objects (validated before calling Altium so malformed files never trigger modal popups). On create, omit location when using points (location is STEP offset only); on query/update, location is the body's bounding-box center, and expect.step_file is the embedded filename (or \"\" when converting an extruded body to STEP).",
                "You can place symbols directly from an open, unsaved .SchLib (or footprints from an open, unsaved .PcbLib) without saving first.",
            }),
        new Section(
            "rules",
            "Design Rules, DRC, Project Parameters & Variants",
            new[]
            {
                "For design reviews, look well beyond Altium ERC: pull the live compilation report (review_live_design), full netlist (get_netlist), BOM (get_bom), and schematic/PCB objects (query_objects), then inspect the circuit from first principles (power rails, decoupling, pinouts, pull-ups, protection, voltage/current ratings, interfaces, and schematic-to-PCB match).",
                "Use manage_design_rules (list/create/update/delete/reorder/export_rul/import_rul) to inspect or edit all 69 PCB rule kinds non-modally — including priorities, per-layer WIDTH/DIFFERENTIAL_PAIRS_ROUTING overrides & impedance profiles, CLEARANCE matrices, ROUTING_VIA_STYLE, pour/plane/mask/DFM/length-matching typed settings (56 codecs), universal raw_parameters, and modal-free UTF-8 |KEY=VALUE| rule bundles (not Altium GUI binary .RUL). Altium PCB:Undo does not revert IPCB_Rule changes; use dry_run: true or export_rul before bulk edits, or close without saving to discard.",
                "Use manage_pcb_classes (list/create_class/update_class/delete_class/create_diff_pair/update_diff_pair/delete_diff_pair) to create and edit PCB Net, Component, Differential Pair, Layer, Pad, Polygon, and other classes plus PCB Differential Pairs before scoping design rules to them.",
                "Use manage_drc_options (get/update) to inspect or toggle which rule kinds run during Online DRC vs. Batch DRC, max_violation_count, shorting-copper checks, plane warnings, sub-net details, and PCB health checks (outside Altium PCB:Undo).",
                "Start large project reviews with get_project_summary for a low-token orientation (document counts, variants, prefix breakdown, power/ground rails, net classes, available parameters, and open PCB snapshot) before pulling detailed netlists or object queries.",
                "Use compare_sch_pcb (with optional open_report: true) for a non-modal Schematic-to-PCB ECO diff checking missing/extra components, footprint/comment/UniqueID mismatches, unlinked_on_pcb (PCB components with blank SourceUniqueId whose designator matches the schematic — sets is_in_sync: false), net diffs, and pin-to-pad net mismatches.",
                "Headless Schematic-to-PCB ECO (update_pcb) & component linking (link_components): for brand-new projects, save newly created .PrjPcb/.SchDoc/.PcbDoc files once with save_documents before calling update_pcb (unsaved new files return 409 unsaved_document), preview with update_pcb(dry_run: true) first (include_rooms defaults false; auto_link_by_designator: true cannot be combined with dry_run: true), then apply with update_pcb(dry_run: false) (Altium Designer 25+; AD 24.10 returns 501 unsupported_altium_version). If compare_sch_pcb reports unlinked_on_pcb, run link_components (AD 24.10-26.12, single Ctrl+Z Undo step, supports explicit_links and dry_run: true) before update_pcb so existing board parts update in place.",
                "Use get_layer_stack to inspect physical copper/dielectric stackup layers, roughness, electrical settings, substacks, controlled impedance profiles (single-ended & differential with Simbeor RLGC and propagation_delay_ns_per_m), drill/via pairs, xSignal pin-pairs, and optional Material Library / template catalogs. Pair with evaluate_impedance (read-only live Simbeor 2D solver with stackup_overrides, custom_stackup, multi-layer batch_sweeps, and .sls export) and manage_layer_stack (23 LSM actions including render_diagram PNGs, profile/stackup editing, compute_impedance, exports, and via spans).",
                "Use get_bom (with optional variant and open_report: true) for grouped/flat BOM extraction with live ActiveBOM supplier pricing, stock, and lifecycle status, and manage_activebom to audit ActiveBOM supply-chain health or non-modally add alternates, custom rows, and catalog edits. Use manage_a365_releases to inspect managed project release history and release readiness.",
                "Run run_drc and get_unrouted for non-modal rule and ratsnest checks (always repour_polygons first if polygons changed). If get_session.companion_tools.x3.available is true, you can also run headless `x3 drc <board.PcbDoc> --velocity-source field-solver --rules ... --json`, `x3 timing <board.PcbDoc> --json`, and `x3 impedance <board.PcbDoc> --json` (or slice routed traces with `--net NET | --diff-pair PAIR | --point X,Y --layer L`, optional `--sweep-freq ...` and `--svg OUT.svg`, reporting Z0(s), antipad voids, and routed-trace parasitic C in pF) on saved boards. Note evaluate_impedance runs in-process on live Altium memory while x3 reads the saved .PcbDoc on disk — use live run_drc/evaluate_impedance for unsaved edits (or save first), and never run --back-annotate-vias onto an open .PcbDoc.",
                "Use manage_project_parameters for project-level parameters (.PrjPcb), manage_project_variants for assembly variants, and manage_comments for A365 collaboration threads.",
            }),
        new Section(
            "multiboard",
            "Multi-Board Systems (.PrjMbd, .MbsDoc, .MbaDoc)",
            new[]
            {
                "Headless-first split with `x3`: when get_session.companion_tools.x3.available is true, prefer headless `x3 inspect projects`, `x3 compile <project.PrjMbd>`, `x3 inspect system-nets <project.PrjMbd> --json`, and `x3 inspect mba <file.MbaDoc|project.PrjMbd> --json` BEFORE opening heavy Multi-Board projects or assemblies in Altium. Reserve live Altium MCP tools for unsaved edits, live .MbsDoc System ERC/interactive reports (get_multiboard_system), safe cross-board net refactoring (refactor_net), or 3D actions on an already-open .MbaDoc (manage_multiboard_assembly).",
                "Why .MbaDoc stalls Altium's UI: opening a 3D .MbaDoc forces sequential OCCT/C3D STEP tessellation on Altium's STA UI thread; repeated C0 board slots (for example 10-up card slots) do not share OCCT .xbf caches, causing hundreds of redundant ASCII STEP parses and multi-minute freezes. Agent Monkey never auto-opens a closed .MbaDoc (returning 409 mba_not_open with x3 commands), and open_project runs a fast off-UI ZIP central-directory pre-flight that emits advisory warnings[] when a .PrjMbd references heavy or uncached .MbaDoc archives.",
                "Open .PrjMbd projects with open_project and inspect child documents with list_project_documents (.MbsDoc reports kind \"SdDoc\"; .MbaDoc reports kind \"MultiBoardAssembly\"). focus_project never opens .MbaDoc or .IntLib (preferring .MbsDoc/.SchDoc/.PcbDoc, or returning 409 mba_not_open if a .PrjMbd only contains a .MbaDoc). Single-board review_live_design and get_netlist reject .PrjMbd projects to prevent accidental .MbaDoc compiles — use get_multiboard_system or headless x3 compile / x3 inspect system-nets instead.",
                "Use get_multiboard_system (with optional open_report: true) to compile ONLY the .MbsDoc (via IDocument.DM_Compile, never touching .MbaDoc), read the pinned .MbsDoc ISdDocument, compute cross-board Union-Find system netlists, detect net alias mismatches and C0 repeated-board fanout hazards, run System ERC, and open the interactive multiboard_system WebView report.",
                "Use refactor_net (defaults to dry_run: true) to rename nets safely across child boards (covering net_label, port, sheet_entry, off_sheet_connector, power_port, harness_entry, and hidden pin net names) with fail-closed C0 fanout and target-net collision gates.",
                "Multi-Board assembly (.MbaDoc) part positions (x, y, z) are always in millimetres (mm) and rotations (rotation_x, rotation_y, rotation_z) are in degrees using Altium MBA's SharpDX row-vector transform convention. On an already-open .MbaDoc, update_objects (SetPartTransform) repositions parts in milliseconds without re-tessellating 3D models; on a closed heavy .MbaDoc, avoid opening it in Altium just to move parts — use public altium-monkey Python (`AltiumMbaDoc.from_file(...).write_poses(...)`) on disk while closed (offline writes do not re-solve live 3D mates). Use manage_multiboard_assembly (only on an already-open .MbaDoc) for update_all_parts, update_part, export_step, and measure_clearance (bounded by a 30-second UI-thread wall-clock budget, returning truncated: true with best clearance so far if exceeded).",
                "Use get_harness on open Harness Wiring Diagrams (.HarDoc) and Layout Drawings (.LdrDoc) to inspect connectors, wires (colors/endpoints), cables, splices, and bundles with drawn/manual lengths.",
                "Note: opening an older-format .MbaDoc in Altium can occasionally trigger an Altium version-upgrade prompt; if another request arrives while a modal is up, handle 503 altium_busy cleanly.",
            }),
        new Section(
            "visual",
            "Visual Inspection, Embedded WebView Reports & Messages Panel",
            new[]
            {
                "Use capture_view (live document views) and manage_layer_stack(action: \"render_diagram\") (transmission-line cross-sections and board-stackup diagrams) to inspect designs via native MCP image/png content blocks without stealing desktop focus.",
                "Use open_report for structured interactive Monkey Kit HTML reports (template: design_review, multiboard_system, or custom) with customizable theme/font/accent_color/custom_css, attached capture_view screenshots, and live CSRF-proof Altium cross-probe buttons (zooming parts, highlighting nets, or opening documents).",
                "Use open_webview for any freeform local .html file or inline HTML document served on /views/<token>/... inside Altium's center-pane WebView tab. To match the Altium Monkey doc theme, link /docs/assets/altium-monkey-theme.css and /docs/assets/fonts/altium-monkey-stroke-fonts.css and use the --mk-* CSS tokens (var(--mk-bg), var(--mk-panel), var(--mk-text), var(--mk-accent), var(--mk-border) with data-theme=\"amber\" or \"light\") rather than hardcoding generic slate/dark colors. For PCB/SI SVG trace maps, always draw the full board outline (kinds: [\"board_outline\"]), reference landmarks (key component outlines/designators, plane/moat polygons, scale bar), mouse-wheel zoom + drag pan + Fit controls, and toggleable impedance/plane/label overlays wired to window.agentMonkey.probe(...).",
                "Interactive WebView forms & drawing surfaces: every HTML page opened with open_webview or open_report automatically gets window.agentMonkey.submit(payload, eventName) (CSRF-protected via ephemeral X-View-Nonce on POST /views/<token>/submit) and window.agentMonkey.probe(req). Read user submissions (approved forms, edited parameter tables, or drawn board placement polygons) off the Altium UI thread with get_webview_responses(view_token, since_sequence, wait_ms).",
                "Pass project_path to open_report or open_webview (save_to_project: true) to save reports under <project_dir>/.agent_monkey/reports/ (automatically gitignored via .agent_monkey/.gitignore) and list them in the Agent Monkey panel's dedicated Reports tab.",
                "Use post_message to post timestamped info/success/warning/error updates (with optional clickable Open Report or Show in Altium links) into the Agent Monkey panel's Messages tab alongside live MCP/API activity.",
                "Clickable live links in Agent Terminal: plain designators (R2, U14), component+pin (U14.12, J3-4), Altium docs (Power.SchDoc, Board.PcbDoc), projects (Board.PrjPcb), report URLs/.agent_monkey/reports/*.html paths, and explicit altium:// links (altium://sch/R2, altium://pcb/R2, altium://refs/U1,C1,C2, altium://pin/U14/12, altium://net/NET_NAME, altium://doc/Power.SchDoc, altium://project/Board.PrjPcb, altium://symbol/Lib.SchLib/Name, altium://footprint/Lib.PcbLib/Name) all jump straight into Altium.",
                "WebView cross-probing: pages opened with open_report or open_webview can call window.agentMonkey.probe(...) with show_objects, show_designator, show_designators, show_pin, show_net, show_violation, show_library_item, focus_project, or open_document.",
                "Standard /llms.txt endpoint: fetch http://127.0.0.1:<port>/llms.txt (or /docs/llms.txt) without auth on loopback for a plain-text summary of live MCP tools, review rules, clickable link syntax, and docs links.",
            }),
        new Section(
            "altium_monkey",
            "Pairing Live Agent Monkey API with Public altium-monkey Python (uv) & OutJobs",
            new[]
            {
                "Use Agent Monkey (live MCP/HTTP API) for interactive co-design in an open Altium session: live edits with Ctrl+Z Undo, live netlist/ERC/DRC, non-modal OutJobs (create_outjob / run_outjob), visual capture, selection/show_objects cross-probing, and embedded WebView reports.",
                "Install uv and run public altium-monkey Python (for example: uv run --with altium-monkey python <script.py>) for anything not supported via the live MCP/API tools, as well as custom BOM scripts, supplier/cost rollups, bespoke engineering/verification reports, or bulk direct-to-file library/document synthesis. Never write Altium .pas (DelphiScript) scripts if it can be avoided.",
                "Combine both smoothly: have a uv + altium-monkey script generate a custom BOM or analysis HTML file under <project_dir>/.agent_monkey/reports/ and display it right inside Altium with open_webview (or pass structured findings to open_report for live cross-probe links).",
                "For native Altium manufacturing outputs (Gerber, NC Drill, ODB++, IPC-2581, Pick & Place, STEP, PDFs), use create_outjob (preset: fab_pack) and run_outjob — Agent Monkey stages a sanitized OutJob copy so CAMtastic/PDF viewers and overwrite modals never pop.",
                "Optional companion CLI `x3` (reported in get_session.companion_tools.x3): when installed, run `x3 drc <board.PcbDoc> --velocity-source field-solver --rules ... --json`, `x3 timing <board.PcbDoc> --json`, and `x3 impedance <board.PcbDoc> [--net NET | --diff-pair PAIR | --point X,Y --layer L] [--svg OUT.svg] --json` for fast headless batch DRC, timing/skew, board impedance profile audits, and trace cross-section slicing (local width/gap/coplanar pours/antipad voids, routed-trace parasitic C in pF, frequency sweeps) on saved boards; and for Multi-Board systems, prefer headless `x3 inspect projects`, `x3 compile <project.PrjMbd>`, `x3 inspect system-nets <project.PrjMbd> --json`, and `x3 inspect mba <file.MbaDoc|project.PrjMbd> --json` to inspect system netlists, poses, mates, and 3D STEP/.xbf cache health without opening or stalling Altium (if absent, download optionally from https://github.com/wavenumber-eng/altium_monkey/releases). Because x3 reads saved files on disk (whereas evaluate_impedance, run_drc, and get_multiboard_system read live Altium memory), use live tools for unsaved edits (or save first) and never run `--back-annotate-vias` onto a .PcbDoc currently open in Altium.",
                "CRITICAL CONCURRENCY RULE: Never edit an open Altium document directly on disk with an offline Python script while it is open in Altium — close it first (or generate a new library file and attach via add_document) to avoid Altium's blocking 'File modified outside editor' dialog. Read-only Python inspection is always safe (call save_documents first if you want unsaved edits visible on disk).",
            }),
        new Section(
            "safety",
            "Safety, Concurrency, Undo & Error Handling",
            new[]
            {
                "Always query_objects before update_objects: every change requires an exact expect block matching live values so concurrent human edits are never silently overwritten.",
                "Use dry_run: true on complex create_objects, update_objects, delete_objects, annotate_schematics, update_pcb, or link_components batches to validate everything before mutating Altium memory.",
                "One call = one Ctrl+Z Undo step for schematic/PCB object edits (including create_objects cloud component placement), and Agent Monkey never silently saves your design files (except creating a brand-new empty file on create_document). Exceptions outside Altium Undo (PCB design rules via manage_design_rules, PCB DRC options via manage_drc_options, Layer Stack Manager edits via manage_layer_stack, sync_cloud_components, manage_vcs, manage_activebom, enabling a disabled mechanical layer, renaming a union, creating/adding a document) are flagged in receipt notes — use dry_run: true or export_rul / export_stackup snapshots before bulk edits, or close without saving to discard.",
                "If Altium has a modal dialog open, queued requests fail fast with HTTP 503 / code \"altium_busy\" — ask the engineer to dismiss the dialog and retry.",
                "Use get_session for detected ui_theme (\"dark\" | \"light\"), ui_theme_name, and ui_theme_pending_name; use get_preferences (scope: summary/servers/server/internal/typed) and update_preferences (dry_run, atomic expect, backup_path, previous_values rollback, secret denylist) to inspect or change Altium preferences safely.",
            }),
    };

    public static IReadOnlyList<Section> GetSections(string? topic)
    {
        string normalized = (topic ?? "all").Trim().ToLowerInvariant();
        if (normalized.Length == 0 || normalized == "all")
        {
            return AllSections;
        }

        return AllSections.Where(s => string.Equals(s.Topic, normalized, StringComparison.OrdinalIgnoreCase)).ToList();
    }
}
