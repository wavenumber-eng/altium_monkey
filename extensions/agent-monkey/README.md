# Agent Monkey

Agent Monkey is an Altium Designer extension that lets AI agents (Claude Code,
Codex, Google Antigravity, Gemini CLI) and scripts work directly with the Altium
session you already have open. It runs inside `X2.exe` and serves your live,
in-memory design over a loopback MCP endpoint and JSON API.

It ships with **76 MCP tools** covering full non-modal project and document
lifecycle management (`open_project`, `close_project`, `open_document`,
`close_documents`, `remove_document`, `compile_project`, `save_documents`),
schematic, PCB, and library editing,
Altium 365 cloud workspace search/inspection/download/placement/sync/component creation/releases/ActiveBOM/managed projects/VCS/tasks/lifecycle/comments,
PCB routing context and non-modal routing assist, DRC/ERC, headless
Schematic-to-PCB ECO (`update_pcb`), component linking (`link_components`), and
ECO diff (`compare_sch_pcb`), ActiveBOM, full Layer Stack Manager editing and live Simbeor 2D
controlled-impedance solving (`evaluate_impedance`, `manage_layer_stack`),
programmatic OutJobs, Multi-Board and harness analysis, Altium Preferences,
interactive embedded WebView reports, and an in-Altium **Agent Terminal**
(`agy`, `claude`, `codex`, or `PowerShell`).

> **First public release:** This is the initial release of Agent Monkey for
> Altium Designer. Expect some sharp edges across Altium versions, panel
> layouts, and live SDK workflows — please report bugs or rough spots on
> [GitHub Issues](https://github.com/wavenumber-eng/altium_monkey/issues).

## Requirements

- **Prebuilt GitHub Release zip (`.\install.ps1`):** Windows x64 with Altium
  Designer, Altium Designer Develop, Altium Designer Agile, or another `.NET 6`,
  `.NET 8`, or `.NET 10` Altium Designer tier edition **24.10.1 or later**. Close
  Altium before installing. **No separate `.NET` or Python
  runtime is required:** the bundled `agent-monkey-bridge.exe` is a standalone
  NativeAOT executable, and release zips also bundle `tools\x3\` (`x3.exe`,
  `/MT geometer.exe`, `native-build-receipt.json`, and `licenses/`), which
  `install.ps1` copies into `%LOCALAPPDATA%\AgentMonkey\bin\`. Run PowerShell
  as Administrator only if `%ProgramData%\Altium` is write-restricted on your
  machine.
- **Building from a git clone (`.\install.ps1 -FromSource` / development):**
  - `.NET 10 SDK` (`global.json` allows `10.0.100+` / later majors) **plus
    `.NET 8 Runtime` (or `.NET 8 SDK`)** to run `AgentMonkey.Core.Tests`
    (`net8.0`).
  - **Node.js 20+ with `npm`** — required for **all** `-FromSource` /
    `package.ps1` builds (bundles offline HTML docs with zero npm installs) as
    well as `contracts/` TypeSpec generation.
  - **Visual Studio Build Tools (Desktop development with C++)** for standalone
    NativeAOT `agent-monkey-bridge.exe` (optional for `-FromSource`, which falls
    back with a warning; required for `update-dist.ps1` and
    `package-release.ps1`).
- **Host integration tests only:** `uv` with Python 3.12–3.14 (`>=3.12,<3.15`).

See [Building from Source & Toolchains](docs/guides/building.md) for the full
prerequisites matrix, command reference, and troubleshooting guide.

## Quick Start & Install

- **From a GitHub Release zip** (includes prebuilt `dist\` packages):

  1. **Close Altium Designer** and install into every supported Altium
     installation found on this machine:

     ```powershell
     powershell -ExecutionPolicy Bypass -File .\install.ps1
     ```

- **From a public git clone** (`dist\` is not committed in public git):

  1. **Close Altium Designer**, build from source, and install against each
     detected Altium installation (requires `.NET 10 SDK` and `Node.js 20+`):

     ```powershell
     powershell -ExecutionPolicy Bypass -File .\install.ps1 -FromSource
     ```

2. **Register installed AI clients** (Claude Code, Codex, Antigravity, Gemini
   CLI — works with Altium open or closed):

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\install\setup-clients.ps1
   ```

3. **Start Altium Designer** and verify the server answers:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\status.ps1
   ```

Other operator commands:

```powershell
.\install.ps1 -AltiumRoot 'C:\Program Files\Altium\<install-folder>'
.\install.ps1 -FromSource             # build against each installation instead of using dist\
.\install.ps1 -DryRun                 # show what would be installed
.\uninstall.ps1                       # remove from all profiles
.\uninstall.ps1 -RemoveUserData       # also unregisters MCP clients and deletes %LOCALAPPDATA%\AgentMonkey\ (token, log, bridge, terminal settings)
```

### Guides

- [Install & Client Setup](docs/guides/install.md) · [Building from Source & Toolchains](docs/guides/building.md) · [Agent Terminal](docs/guides/agent-terminal.md) · [MCP & HTTP Transport](docs/guides/mcp.md)
- [Unified Object Model](docs/guides/object-model.md) · [Schematic Authoring](docs/guides/schematic-editing.md) · [PCB Layout, Routing & Stackup](docs/guides/pcb-editing.md) · [Library Authoring](docs/guides/library-authoring.md) · [Altium 365 & Cloud Workspace](docs/guides/a365.md)
- [Rules, Classes, DRC & Variants](docs/guides/verification-and-project.md) · [Visual Capture & Reports](docs/guides/visual-capture.md) · [Multi-Board Design](docs/guides/multiboard.md) · [OutJobs](docs/guides/outjobs.md)
- [x3 Companion CLI](docs/guides/x3-cli.md) · [Impedance Field Solver Deep Dive](docs/guides/impedance-solver.md) · [Co-Design Recipes](docs/guides/recipes.md) · [Agent Tips & Tricks](docs/guides/agent-tips.md) · [API Architecture](docs/guides/api-architecture.md)

### Packages and Altium versions

`dist\` holds one prebuilt package per entry in `identity.json` `packages`
(shipped in GitHub Release zips).
Install picks a package by what the Altium installation itself runs, never by
its product name, version, or folder name:
- its .NET runtime, from `X2.runtimeconfig.json`;
- its DevExpress family, from `System\DotNet\DevExpress.Wpf\DevExpress.Data.v<family>.dll`,
  for extensions whose packages name one (Agent Monkey uses no DevExpress).

| Package | Fits | Built on |
| --- | --- | --- |
| `dist\net6.0\` | .NET 6 Altium: 24.10.1 to 25.x (Designer, Develop, Agile, or other tier editions) | Altium 24.10.1 |
| `dist\net8.0\` | .NET 8 Altium: 26.1.1 to 26.11.x (Designer, Develop, Agile, or other tier editions) | Altium 26.1.1 |
| `dist\net10.0\` | .NET 10 Altium: 26.12.2 and later (Designer, Develop, Agile, or other tier editions) | Altium 26.12.2 |

[`altium-releases.json`](altium-releases.json) records which .NET and DevExpress
each Altium release runs, from each release's own setup. It is a record only:
an installation missing from it (a newer release) still installs if its runtime
fits a package, and `status.ps1` says which installations it does not list.

Each package is built on the release its `build_host` names, the oldest release
it fits, so it calls nothing that release lacks. Plain Altium Designer, Develop,
Agile, and other tier editions of one release run the same code, so any
supported edition builds it.

For each Altium installation, `install.ps1` does the following:

1. Picks the package that fits it. With `-FromSource`, it first builds and
   packages against that installation's own assemblies.
2. Copies the package into that installation's own profile (named by its
   `System\PrefFolder.ini`) and registers it, all-or-nothing, rolling back if
   any step fails.
3. Installs the local `stdio` bridge at `%LOCALAPPDATA%\AgentMonkey\bin\agent-monkey-bridge.exe`
   and, when `tools\x3\` is bundled (GitHub Release zips), copies `x3.exe`,
   `/MT geometer.exe`, `native-build-receipt.json`, and `licenses/` into
   `%LOCALAPPDATA%\AgentMonkey\bin\`. If that copy fails, it prints a warning
   that says how to fix it; the extension is still installed.
4. Creates the bearer token on first install, and keeps it afterwards.

An installation is skipped, with a message, when no package fits it, when this
folder does not hold its package, or when that Altium has never been started
(start it once, close it, then run `install.ps1` again). When every
installation is skipped the install fails; `-SkipIfUnavailable` succeeds
instead. It works the same from the repository and from a plain copy of this
folder.

Uninstalling removes Agent Monkey's registry entry and leaves the rest of the
profile's extension registry as it was.

## The server

| | |
| --- | --- |
| Address | `http://127.0.0.1:8770` (auto-falls back to `8771`–`8789` for additional Altium windows, or pins to `AGENT_MONKEY_PORT`, `1024`–`65535`) |
| Unauthenticated loopback routes | `GET /health` (`agent_monkey.server_info`), `GET /llms.txt`, and `GET /docs/*` (embedded `/views/*` and `/terminal/*` use per-session capability tokens and nonces) |
| Host check | `Host` must be `127.0.0.1:<port>` or `localhost:<port>` |
| Origin check | Requests carrying an `Origin` header (browsers) are refused on API and MCP routes |
| Limits | 16 KiB of headers, 1 MiB of body, 32 concurrent HTTP connections (upgraded terminal WebSockets release their HTTP slot). A request must arrive within 30 s; its handling timeout is 180 s |
| Multi-instance ports | Bound exclusively. The first Altium window claims `:8770`, and additional Altium windows automatically claim `:8771`–`:8789` (up to 20 concurrent instances). Each instance registers its PID and port under `%LOCALAPPDATA%\AgentMonkey\instances\<pid>.json` and injects `AGENT_MONKEY_PORT=<port>` into its embedded Agent Terminal so agents launched inside a window always talk to that window. Run `status.ps1` or open the **Status** tab to see active ports; external MCP clients can target a secondary window with `AGENT_MONKEY_PORT=<port>` or `agent-monkey-bridge --port <port>`. If you explicitly set `AGENT_MONKEY_PORT` before starting Altium and that pinned port is busy, Agent Monkey fails clearly without jumping ports and lets you click **Retry Server** in the panel |
| Token | `%LOCALAPPDATA%\AgentMonkey\token`, readable only by your user account. Every `POST /mcp` and `POST /api/v1/ops/*` call requires it as `Authorization: Bearer <token>` |
| Log | `%LOCALAPPDATA%\AgentMonkey\agent-monkey.log` |
| Altium thread | Every Altium call is strictly serialized one at a time on Altium's UI thread (no re-entrancy during Altium message pumps), with at most 4 in-flight (1 active + 3 waiting). A queued operation waits up to 35 s behind an active operation and up to 20 s for Altium's UI thread to pick up the head item before being dropped without running. Once started, it gets 120 s; after that the caller gets `altium_timeout`, though the operation still finishes, so check the design before retrying. While Altium shows a modal dialog, operations fail immediately with `altium_busy` |

## The panel & Agent Terminal

Altium lists an **Agent Monkey** panel under its Panels button (bottom right),
and the command `ad-agent-monkey:ShowPanel` opens it. Five tabs sit flush-left
at the top of the panel with a compact status dot + port (`● :8770` or
`● :8771`) and `?` docs button aligned on the right (automatically hidden when
the panel is docked narrow):

- **Terminal:** Embedded multi-tab Windows ConPTY terminal for **Antigravity (`agy`)**,
  **Claude Code**, **Codex**, or **PowerShell** — pre-loaded with your focused
  project folder, per-instance `AGENT_MONKEY_PORT`, live Altium context, Quick
  Prompts, font size (`A-`/`A+`), `Clear`, clickable cross-probe links, and
  automatic reconnect/reattach. Undock or float the **Agent Monkey** panel using
  Altium's built-in panel docking whenever you want a floating window.
- **Reports:** Dedicated timestamp-sorted view of saved `.agent_monkey/reports/`
  outputs across open projects (with live count badge), one-click **Open**
  (Altium WebView tab, separate from Docs), **↗** (external browser),
  **Reports Folder**, and **Refresh**.
- **Messages:** Streams live MCP/API activity (tool name, timing, status, errors)
  alongside agent notifications posted with `post_message` (with unread badge
  and auto-focus on `focus_panel: true`), filter buttons, **Clear**, and
  clickable **Open Report**, **Show in Altium**, and **Open Document** actions.
- **Status:** Shows live server status, any secondary port fallback notice and
  active Altium instances, MCP/HTTP endpoints, token and bridge status
  (right-click any value to copy), and quick buttons for **Retry Server** (when
  not serving), **Open Log**, **Reload Terminal**, **Docs**, **Docs in Browser ↗**,
  and **Refresh**.
- **Setup:** Embedded MCP & API setup with one-click **Setup Local AI Clients**,
  **Copy Stdio MCP Config**, bridge/token status, and collapsible **Direct HTTP
  / Mac VM / Remote API Access** (reveal/copy/rotate bearer token plus SSH
  tunnel and HTTP MCP snippets). Shows **Setup!** in bold when the local bridge
  or token needs attention.

Run `ad-agent-monkey:ShowAgentTerminal` to jump straight to the **Terminal** tab,
or `ad-agent-monkey:ShowMcpSettings` to jump straight to the **Setup** tab.

The panel never opens a modal dialog. If it cannot load, it shows a line of text
pointing to the log.

## AI Clients (Claude Code, Codex, Antigravity, Gemini CLI)

`scripts\install\setup-clients.ps1` registers `agent-monkey` with every
installed client — **Claude Code**, **Codex**, **Google Antigravity (`agy`)**,
and **Gemini CLI (`gemini`)** — using the bundled local `stdio` bridge
(`%LOCALAPPDATA%\AgentMonkey\bin\agent-monkey-bridge.exe`):

- **Zero tokens in client configs:** The bridge reads
  `%LOCALAPPDATA%\AgentMonkey\token` directly and forwards JSON-RPC to
  `http://127.0.0.1:<port>/mcp`. No plaintext tokens are written to
  `~/.claude.json`, `~/.gemini/config/mcp_config.json`, or `AGENT_MONKEY_TOKEN`.
- **Automatic token rotation:** Run `setup-clients.ps1 -RotateToken` (or click
  **Rotate Token** on the **Setup** tab) and the bridge picks up the new token
  on the next call without restarting your clients.
- **Direct HTTP & Mac VM SSH tunnels:** Pass `setup-clients.ps1 -Mode http` if
  you want direct Streamable HTTP URLs on Windows, or open the **Setup** tab
  in Altium for a ready-to-paste `ssh -L 8770:127.0.0.1:8770` tunnel snippet.
- **Unregister:** Run `setup-clients.ps1 -Remove` to remove all client entries.

The HTTP MCP endpoint (`POST /mcp`) speaks MCP `2026-07-28` (`server/discover`,
`tools/list`, `tools/call`) and the initialization-based versions `2025-11-25`,
`2025-06-18`, and `2025-03-26`:
- Each `POST /mcp` request returns one JSON object (`GET /mcp` returns `405`).
- Each tool returns both `structuredContent` and JSON text.
- Tools carry MCP annotations (`readOnlyHint`, `destructiveHint`,
  `idempotentHint`) so clients know which calls only read, which change the
  view, and which edit open documents in memory.
- Problems the agent can act on (such as `altium_busy` or a closed document)
  return `isError: true` with an `agent_monkey.error` payload.

## 76 MCP Tools & JSON API

Every MCP tool is also callable directly as `POST /api/v1/ops/<name>` with a
JSON object body (an empty body means `{}`). Results come straight from Altium's
memory, including unsaved edits. `contracts/main.tsp` is the exact schema, and
the built-in HTML docs (`node docs/scripts/build-docs.mjs --serve`, or **Open
Docs** in the Altium panel) list every argument and response field.

| Area | Count | Tools |
| --- | --- | --- |
| Session, Projects, Preferences & Collaboration | 17 | `get_session`, `get_preferences`, `update_preferences`, `get_project_summary`, `list_projects`, `open_project`, `focus_project`, `close_project`, `list_project_documents`, `create_project`, `create_document`, `add_document`, `remove_document`, `open_document`, `close_documents`, `save_documents`, `manage_comments` |
| Unified Design Objects | 9 | `query_objects`, `create_objects`, `update_objects`, `delete_objects`, `get_selection`, `show_objects`, `annotate_schematics`, `repour_polygons`, `route_assist` |
| Libraries, A365 Cloud & Source Lookup | 18 | `list_installed_libraries`, `manage_installed_libraries`, `search_library_components`, `list_cloud_libraries`, `search_cloud_components`, `get_cloud_item`, `download_cloud_item`, `browse_cloud_workspace`, `list_managed_projects`, `manage_managed_project`, `get_vcs_status`, `manage_a365_tasks`, `manage_cloud_lifecycle`, `sync_cloud_components`, `manage_vcs`, `create_cloud_component`, `resolve_component_source`, `open_component_source` |
| Verification, ECO, Stackup, Impedance, BOM, Rules & Variants | 20 | `compile_project`, `review_live_design`, `get_netlist`, `compare_sch_pcb`, `update_pcb`, `link_components`, `get_layer_stack`, `evaluate_impedance`, `manage_layer_stack`, `get_routing_context`, `get_bom`, `manage_activebom`, `manage_a365_releases`, `manage_design_rules`, `manage_pcb_classes`, `manage_drc_options`, `run_drc`, `get_unrouted`, `manage_project_parameters`, `manage_project_variants` |
| OutJobs & Manufacturing Outputs | 2 | `create_outjob`, `run_outjob` |
| Multi-Board Systems, Harness & Net Refactoring | 4 | `get_multiboard_system`, `refactor_net`, `manage_multiboard_assembly`, `get_harness` |
| Visual Capture, Interactive WebView Reports & Panel | 6 | `capture_view`, `open_report`, `open_webview`, `get_webview_responses`, `post_message`, `get_agent_guide` |

### How Live Editing Works

- **Same object model across documents:** `query_objects`, `create_objects`,
  `update_objects`, `delete_objects`, `get_selection`, and `show_objects` work
  across `.SchDoc`, `.PcbDoc`, `.SchLib`, `.PcbLib`, `.MbsDoc`, and `.MbaDoc`.
  Results are flat records with `id`, `kind`, and `parent`.
- **Exact units and origins:** Pass `units` as `"mil"` (default), `"mm"`, or
  `"nm"`, snapped to Altium's `0.0001 mil` (`2.54 nm`) grid. Board coordinates
  are relative to the user origin; sheet coordinates start at the bottom-left
  corner; `.MbaDoc` 3D poses are always in `mm`.
- **Full validation before anything changes:** `create_objects`,
  `update_objects`, and `delete_objects` check the whole batch up front. If
  anything is invalid, nothing changes and the error lists every issue. Pass
  `dry_run: true` to preview any batch safely.
- **No stale overwrites (`expect`):** Every change in `update_objects` includes
  the current values it expects to see. If you edited the design in Altium since
  the agent last read it, the call fails instead of overwriting your work.
- **One call = one Ctrl+Z Undo step, never auto-saved:** Object edit batches
  group into one Undo step and leave the document modified in memory so you
  decide when to save (or call `save_documents` explicitly). Actions outside
  Altium's Undo stack (PCB design rules via `manage_design_rules`, PCB DRC
  options via `manage_drc_options`, Layer Stack Manager edits via
  `manage_layer_stack`, renaming a board union, auto-enabling a mechanical
  layer, creating/adding a document) are flagged in the receipt's `notes`.
- **Parent + children in one call (`@ref`):** Give a new parent (`symbol`,
  `footprint`, `component`, `union`, `sheet_symbol`) a `"ref": "u1"` and attach
  its pins, pads, graphics, parameters, or union members via `"parent": "@u1"`
  or `"union": "@u1"` in a single Undo step.
- **Full paths only:** Every file path must be an absolute path (8.3 short names
  like `PROGRA~1` are expanded automatically), and unknown JSON arguments are
  refused.

```powershell
$token = (Get-Content "$env:LOCALAPPDATA\AgentMonkey\token").Trim()
$headers = @{ Authorization = "Bearer $token" }
Invoke-RestMethod -Method Post http://127.0.0.1:8770/api/v1/ops/list_projects -Headers $headers -ContentType application/json -Body '{}'
$query = @{ document_path = 'C:\work\board\power.SchDoc'; filter = @{ kinds = @('component') } } | ConvertTo-Json
Invoke-RestMethod -Method Post http://127.0.0.1:8770/api/v1/ops/query_objects -Headers $headers -ContentType application/json -Body $query
```

## Development

See [Building from Source & Toolchains](docs/guides/building.md) for the
complete prerequisites matrix, direct `dotnet` flags, signing options, and
troubleshooting.

```powershell
.\scripts\build\check.ps1                         # contracts, docs, host-free C# tests, installer tests
node docs\scripts\build-docs.mjs --serve          # build and preview the Monkey Kit HTML docs site
.\scripts\build\package.ps1 -AltiumRoot 'C:\Program Files\Altium\<install-folder>'
.\scripts\build\update-dist.ps1                   # rebuild dist\ on each package's pinned build_host release (requires MSVC)
.\scripts\build\package-release.ps1               # build release zip bundles and SHA256SUMS.txt from dist\ (supports -X3Zip and -Sign)
.\scripts\build\check-copy-out.ps1 -SkipAltium    # host-free copy-out self-containment check (matches CI)
.\scripts\build\check-copy-out.ps1                # full copy-out check including Altium packaging
cd tools\host-runner
uv run --no-project python -m agent_monkey_host smoke --altium-root 'C:\Program Files\Altium\<install-folder>'
uv run --no-project python -m agent_monkey_host read-tools --altium-root 'C:\Program Files\Altium\<install-folder>'
uv run --no-project python -m agent_monkey_host mcp --altium-root 'C:\Program Files\Altium\<install-folder>'
```

Each package records, in `build-provenance.json`, a hash of every source file
it was built from, taken with LF line endings. `Test-ExtensionDist` compares
them with the current source. `update-dist.ps1` ends with it, and the
pull-request workflow runs it as its own step.
- After a source change, run `update-dist.ps1` last, and commit `dist\` with the
  change.
- It builds each package on the Altium release its `build_host` names, and
  fails, naming the release, if that release is not installed.
  `Test-ExtensionDist` fails if a prebuilt package was built anywhere else.
- The module targets `net6.0-windows`, `net8.0-windows`, and `net10.0-windows`.
  Build one with `-f`: a `.NET 10` Altium's assemblies do not compile into the
  `.NET 6` or `.NET 8` module.

The contracts are TypeSpec first:
- `contracts/main.tsp` defines every operation. Its doc comments become the MCP
  tool descriptions.
- `npm run generate` in `contracts/` writes these files:
  - the JSON Schemas in `src/AgentMonkey.Core/Schemas/`;
  - the OpenAPI document;
  - the MCP tool list;
  - the C# operation list.
- `npm run check` fails if any of those files is stale.
- Never edit generated files by hand.

Host tests start Altium on a hidden desktop and drive it over HTTP:
- `smoke` checks the server.
- `read-tools` calls the session, query, and show tools on a disposable copy of
  `tests/fixtures/simple_hierchical`, then verifies the copy is unchanged.
- `mcp` runs the same checks over MCP, adds a review and dry runs of the edit
  tools, and checks the protocol rules. With `--clients`, Claude Code and Codex,
  as registered by `setup-clients.ps1`, each call the tools end-to-end (uses
  model tokens).
- `netlist` runs `get_netlist` on disposable copies of all fixtures and checks
  the results against the full review.
- `review` runs `review_live_design` on disposable copies of all fixtures and
  saves each full review.
- `compile-probe` tries each of Altium's compile entry points on each fixture in
  a fresh Altium and records what each produces and changes.
- `unsaved-edit` renames a net in memory between two reviews and checks that the
  second review sees the new name.
- `panel` opens the panel, checks its tabs and contents, and saves a screenshot
  as `panel.png`.
- `pcb-probe` draws on a disposable fixture board (`rt_super_c1` by default) to
  measure Undo grouping, removal, named unions, disabled layers, copper on a
  net, and save/reopen behavior. Findings are in
  [docs/pcb-drawing.md](docs/pcb-drawing.md).
- `objects` runs `query_objects` on a fixture's board and sheets and verifies
  ids, parents, filters, units, and unmodified files.
- `edits` runs the object edit tools on a fixture's board and sheet (refusals,
  dry runs, round-trip readback, single-step Undo, unions, parameters, and
  save/reopen ID persistence).
- `selection` runs `show_objects`, `get_selection`, and `create_document`.
- `handle-probe` measures PCB GUID and handle persistence across moves, Undo,
  and save/reopen (recorded in [docs/pcb-drawing.md](docs/pcb-drawing.md)).
- `design-rules` runs end-to-end PCB design rules, classes/diff-pairs, DRC
  options, priority reorder, modal-free UTF-8 rule bundle export/import,
  `dry_run`/delete verification, and fresh-session save/reopen persistence.
- `layer-stack` exercises enriched `get_layer_stack`, read-only live Simbeor
  `evaluate_impedance` (forward, `reverse_width`, `reverse_gap`, solder-mask
  sensitivity, standalone `custom_stackup`, multi-layer `batch_sweeps`, `.sls`
  export), `manage_layer_stack` (profiles, traces, `compute_impedance`,
  roughness/layer edits, `render_diagram` over HTTP and MCP image blocks,
  XML/CSV/Simbeor exports, `load_stackup` round-trip, invalid-input error checks), and
  fresh-session save/reopen persistence.
- `schlib` exercises `.SchLib` creation, multi-part symbol authoring, edits,
  and save/reopen round-trips.
- `pcblib` exercises `.PcbLib` creation, footprint/pad/3D STEP body authoring
  and updates, and save/reopen round-trips.
- `sch-authoring` exercises direct in-sheet synthesis, placed symbol/pin/lock/
  `text_frame` edits, wiring, and non-modal annotation.
- `pcb-authoring` exercises board creation, direct in-board component/3D STEP
  body synthesis and updates, copper/vias, polygons, and stackup edits.
- `verification` exercises `run_drc`, `get_unrouted`, `manage_project_parameters`,
  `manage_project_variants`, and OutJobs.
- `visual` exercises `capture_view`, `open_report`, `open_webview`, and
  `post_message`.
- `multiboard` exercises `.PrjMbd`/`.MbsDoc` netlists, `refactor_net`, and
  `.MbaDoc` / harness inspection.
- `project-lifecycle` exercises empty-project `focus_project`, dirty/compile
  counts, `close_project` (`refuse` / `discard` / `save`), `save_documents`
  (`all_open`), headless `compile_project`, `open_document`, `close_documents`,
  and `remove_document` without Free Document leaks.

Host tests refuse to start while any Altium is running and always end the Altium
they start. Each run keeps its results, responses, and log under
`artifacts/host-tests/`. Passing runs delete disposable copies (`--keep-copies`
keeps them). A watchdog records every window and screenshots any unexpected
dialog without clicking it (with one narrow, opt-in startup exception: closing
Altium's `"Update Available"` startup nag via `WM_CLOSE` when
`dismiss_startup_update_nags` is enabled, recorded in `dismissed_startup_nags`).

The host-test runner marks its Altium with `AGENT_MONKEY_HOST_TEST=1`. Only such
a session accepts the transport-only `host_test_*` operations.

## Layout

| Path | Contents |
| --- | --- |
| `contracts/` | TypeSpec source, generator scripts, generated OpenAPI |
| `src/AgentMonkey.Core/` | Host-free core: generated contracts, strict JSON framing, the loopback server, MCP |
| `src/agent-monkey-bridge/` | Local `stdio`-to-HTTP MCP bridge (`agent-monkey-bridge.exe`) |
| `src/ad-agent-monkey/` | The Altium module. References Altium assemblies from `$(AltiumRoot)`; they are never copied |
| `docs/` | Guides, HTML docs builder, and measured Altium behavior |
| `libraries/` | Bundled starter generic schematic symbols and SMD footprints |
| `tests/` | Host-free C# tests, installer tests, and public fixture projects |
| `tools/host-runner/` | Hidden-desktop host tests |
| `scripts/` | Build, package, install, and client setup |
| `dist/` | Prebuilt `dist/<runtime>/` packages (shipped in GitHub Release zips), one per `identity.json` package |
| `identity.json` | Name, version, registry identity, source paths, packages and their build hosts, port |
| `altium-releases.json` | The .NET and DevExpress of each Altium release |

## Using this folder as a template

The build and install scripts are generic. These files are shared across every
extension made from this template; keep them byte-identical across extensions
and change them in all of them at once. `Get-ExtensionTemplateFiles` lists them
and `Compare-ExtensionTemplateFiles` names any that differ from another
extension's.

| File | What it does |
| --- | --- |
| `scripts/AltiumExtension.psm1` | Finds Altium installations and their profiles, picks the package that fits, installs all-or-nothing, uninstalls, and checks `dist/` against the source |
| `install.ps1`, `uninstall.ps1`, `status.ps1` | The operator entry points |
| `scripts/build/package.ps1`, `update-dist.ps1` | Build a package against one Altium and rebuild `dist/` on the pinned releases |
| `tests/installer.tests.ps1` | Host-free tests of all of the above |
| `altium-releases.json` | The release table |

For a new extension, copy those files, then:
1. Write `identity.json`: everything before `packages` is read by the shared
   files, and keys after it are the extension's own. The module is
   `src/<module_name>/<module_name>.csproj`, built with `-p:AltiumRoot`,
   `-p:Version`, and `-f <framework>`; an optional
   `src/<module_name>/<module_name>.ins.template` is rendered with `{{VERSION}}`
   and `{{DATE}}`. The optional `install_options` lists extra `install.ps1`
   options, each passed as `-Name value` and handed to the install hooks as
   `Options`.
2. Write `scripts/extension-hooks.ps1` with the six hook functions (before
   build, edit the package, before install, edit the payload, after install,
   status); leave a body empty when there is nothing to do. The before-build
   hook may add `dotnet build` arguments to `BuildArguments`, and the payload
   hook may change the registry title and descriptions (`Registry`).
3. Write `scripts/build/check.ps1` with the extension's own checks; it should
   run `tests/installer.tests.ps1`. Run `Test-ExtensionDist` as its own step in
   the pull-request workflow.
4. Run `scripts/build/update-dist.ps1` and commit `dist/`.

Third-party components are listed in [NOTICE.md](NOTICE.md).
