# Visual Capture & Interactive Reports

Multimodal agents (Gemini, Antigravity, Claude) inspect layouts, pin placement,
silkscreen collisions, and schematic readability far better when they can see
the live document.

`capture_view` returns a size-capped PNG snapshot as a native MCP `image`
content block (`type: "image"`, `mimeType: "image/png"`) alongside metadata,
without opening modal dialogs or grabbing your desktop.

> **Stackup & transmission-line cross-section diagrams:** `manage_layer_stack`
> (`action: "render_diagram"`, `diagram_kind`: `"transmission_line"` or
> `"board_stackup"`) uses the same native MCP `image/png` content block
> contract so multimodal agents can directly view Altium's transmission-line
> cross-sections and stackup diagrams (and optionally save them to
> `output_path` for embedding in `open_report` or `open_webview`).

---

## Usage (`capture_view`)

```json
{
  "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
  "mode": "auto",
  "max_width": 1280,
  "max_height": 960,
  "include_base64": true
}
```

### Capture Modes

| Mode | Behavior |
|---|---|
| `"auto"` *(default)* | Uses Altium's native viewport capture (`window_print`) when the document window is open (including on an inactive Windows virtual desktop, without stealing focus), offloading resize, PNG encoding, and atomic disk writes off Altium's UI thread; falls back to live vector rendering (`vector_render`) when no live non-uniform viewport is available. |
| `"window"` | Requires a visible Altium document window; returns an error if none is open. |
| `"vector"` | Always renders a high-contrast engineering PNG directly from live in-memory Altium primitives (great for headless runs or highlighting specific `object_ids`). |

### Highlighting Objects & Saving to Disk

Pass `object_ids` (an array of `query_objects` IDs — omit the field or pass `[]` when unused, as `null` is rejected by strict input validation) with `mode: "vector"` (or headless `"auto"` fallback) to zoom and highlight specific components or primitives in bright amber/yellow. For live `"window"` or `"auto"` captures of an open document tab, call `show_objects` first to frame and select the target objects. Pass `output_path` (ending in `.png`) to atomically write the PNG to disk as well; set `include_base64: false` when saving background snapshots to disk only.

---

## Interactive WebView Reports (`open_report` & `open_webview`)

Agent Monkey can show HTML design reviews, DRC/ERC summaries, multi-board
topology tables, interactive forms, or custom HTML right inside Altium
Designer's center-pane WebView tab.

### Built-In Interactive Reports (`open_report`)

`open_report` renders a Monkey Kit HTML5 report with KPI summary cards,
filterable and searchable findings, embedded `capture_view` screenshots (with
click-to-zoom lightbox), and **live Altium cross-probe buttons**
(`show_objects`, `show_designator`, `show_designators`, `show_pin`, `show_net`,
`show_violation`, `show_library_item`, `focus_project`, `open_document`):

```json
{
  "template": "design_review",
  "title": "Power Stage Review",
  "project_path": "C:\\Designs\\PowerStage\\PowerStage.PrjPcb",
  "file_name": "power-review.html",
  "style": {
    "theme": "amber",
    "font": "sans",
    "accent_color": "#f5a623"
  },
  "findings": [
    {
      "id": "PWR-01",
      "severity": "warning",
      "category": "Decoupling",
      "title": "C4 placement distance from U1 VCC pin",
      "notes": "Move C4 closer to U1 pin 8 to reduce loop inductance.",
      "document_path": "C:\\Designs\\PowerStage\\PowerStage.PcbDoc",
      "object_ids": [
        "{A1B2C3D4-0001-0002-0003-000000000001}",
        "{A1B2C3D4-0001-0002-0003-000000000002}"
      ],
      "net_name": "VCC_5V",
      "image_path": "C:\\Designs\\PowerStage\\.agent_monkey\\c4-shot.png"
    }
  ]
}
```

> **Tip:** Pass `query_objects` IDs (braced GUIDs on `.PcbDoc`, UniqueIds on
> `.SchDoc`, or `union:<N>`) in `object_ids`, not bare designators like `"U1"`.

- **Templates:** `"design_review"` (default), `"multiboard_system"` (inline SVG
  topology, shared-board warning banner, searchable system netlist and alias
  table), or `"custom"` (arbitrary structured sections and tables).
- **Saved under `.agent_monkey/reports/`:** When `project_path` is passed and
  `save_to_project` is `true` (default), Agent Monkey writes the report to
  `<project_dir>/.agent_monkey/reports/<file_name>` and copies referenced
  images into `<slug>_assets/`.
- **Kept out of Git automatically:** Agent Monkey creates
  `<project_dir>/.agent_monkey/.gitignore` containing `*` so generated reports
  stay untracked. Saved reports appear in the panel's dedicated **Reports** tab
  with one-click **Open**, **Reports Folder**, and **Refresh** buttons.
- **Safe cross-probing (zero secrets on disk):** Saved report files never
  contain your master Bearer token. When serving a report on
  `/views/<token>/...`, Agent Monkey injects a per-view 128-bit `X-View-Nonce`
  valid only for read-only navigation on `POST /views/<token>/probe`
  (`show_objects`, `show_designator`, `show_designators`, `show_pin`,
  `show_net`, `show_violation`, `show_library_item`, `focus_project`,
  `open_document`) and interactive form submissions on
  `POST /views/<token>/submit`.

![Agent Monkey Reports tab inside Altium Designer](../assets/images/ui/reports-tab.png)

*The Reports tab lists saved project and session HTML reports with one-click Open (embedded Altium WebView) and external browser launch.*

### Freeform HTML & Forms (`open_webview`, `get_webview_responses`)

Pass either `file_path` (any local `.html` file; sibling CSS/JS/images in its
folder are served automatically) or inline `html` (optionally with
`project_path` + `file_name` to save into `.agent_monkey/reports/`). To match
the Altium Monkey doc theme (Amber phosphor dark / Light paper + Altium Stroke
fonts), link `/docs/assets/altium-monkey-theme.css` and
`/docs/assets/fonts/altium-monkey-stroke-fonts.css` and style with the
`--mk-*` CSS variables (`var(--mk-bg)`, `var(--mk-panel)`, `var(--mk-text)`,
`var(--mk-accent)`, `var(--mk-border)`, `<html data-theme="amber">` or
`"light"`) instead of hardcoding custom colors. When building interactive PCB or
SI SVG visualizations, include the full **board outline** (`board_outline`),
recognizable landmarks (component outlines/designators, mounting holes/cutouts,
copper plane/moat boundaries, scale bar), **pan & zoom** controls (mouse-wheel
zoom + click-drag pan + `Fit Board` / `Zoom to Net`), and **toggleable
overlays** (impedance callouts, plane fills, labels) wired to
`window.agentMonkey.probe(...)`.

Pages opened with `open_webview` or `open_report` automatically receive two
CSRF-protected JS helpers:
- `window.agentMonkey.probe(req)` — cross-probe Altium from custom HTML buttons
  or tables (`show_objects`, `show_designator`, `show_designators`, `show_pin`,
  `show_net`, `show_violation`, `show_library_item`, `focus_project`,
  `open_document`).
- `window.agentMonkey.submit(payload, eventName)` — let the engineer fill out a
  form or draw on a canvas and send structured input back to the agent via
  `get_webview_responses`.

---

## Messages Panel & Agent Notifications (`post_message`)

The Agent Monkey dockable panel has an always-visible header bar (`Serving :8770`,
**Docs**, **↗** browser docs, and **Setup**) above four tabs:

1. **`Terminal`** — Embedded multi-tab Agent Terminal (`agy`, `claude`, `codex`,
   or `PowerShell`) with Quick Prompts, `Clear`, `A-`/`A+` font size, clickable
   cross-probe links, automatic reconnect/reattach, and **Pop Out** windows.
2. **`Reports`** — Timestamp-sorted list of saved `.agent_monkey/reports/` files
   across open projects (with live count badge), one-click **Open** (in an
   Altium WebView tab separate from Docs), **↗** (external browser), **Reports
   Folder**, and **Refresh** buttons.
3. **`Messages`** — Streams live MCP/API activity automatically (tool name,
   timing, status, errors) alongside explicit agent messages posted via
   `post_message` (`info`, `success`, `warning`, `error`, with unread badge and
   automatic tab focus on `focus_panel: true`), filter buttons (`All`, `Agent`,
   `Activity`, `Warnings`), **Clear**, and clickable **Open Report**, **Show in
   Altium**, and **Open Document** buttons.
4. **`Status`** — Shows live server status, MCP/HTTP endpoints, token and bridge
   status (right-click any value to copy), **MCP & API Setup...**, **Open Log**,
   **Reload Terminal**, and **Refresh**.
