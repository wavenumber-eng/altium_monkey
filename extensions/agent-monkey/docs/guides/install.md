# Installation & Client Setup

Agent Monkey installs directly into your Altium Designer profile and runs inside
the `X2.exe` process. You do not need a background service, Python runtime, or
file export for normal use.

## Requirements

- **OS:** Windows x64
- **Altium:** Altium Designer, Altium Designer Develop, Altium Designer Agile,
  or other `.NET 6`, `.NET 8`, or `.NET 10` Altium Designer tier editions
  **24.10.1 or later**. Altium Designer `24.0`–`24.7` and `23.x` run
  `.NET Framework 4.8` and are automatically skipped by `install.ps1`;
  **`24.10.1+`** is the minimum supported `.NET 6` floor. Close Altium before
  running `install.ps1`.
- **Prebuilt GitHub Release zips need no separate `.NET` or Python runtime:**
  the bundled `agent-monkey-bridge.exe` is compiled with NativeAOT, and release
  zips include the standalone `x3.exe` + `/MT geometer.exe` companion under
  `tools\x3\` (installed automatically to `%LOCALAPPDATA%\AgentMonkey\bin\` for
  fast offline DRC, timing, impedance, 3D, and Multi-Board CLI workflows, and
  also usable standalone). Run PowerShell as Administrator only if
  `%ProgramData%\Altium` is write-restricted.
- **From a git clone (`-FromSource`) / development:**
  - `.NET 10 SDK` (`global.json` allows `10.0.100+` / later majors) **plus
    `.NET 8 Runtime` (or `.NET 8 SDK`)** to run the host-free `net8.0` unit
    test suite.
  - **Node.js 20+ with `npm`** — required for all `-FromSource` / `package.ps1`
    builds (bundles offline HTML docs) as well as `contracts/` TypeSpec
    generation.
  - **Visual Studio Build Tools (Desktop development with C++)** for standalone
    NativeAOT `agent-monkey-bridge.exe` (`-FromSource` falls back with a
    warning if absent; `update-dist.ps1` and `package-release.ps1` require it).
- **Host tests only:** `uv` with Python 3.12–3.14 (`>=3.12,<3.15`).

For the full prerequisites matrix, build/release commands, and troubleshooting,
see [Building from Source & Toolchains](building.md).

## Quick Start

Choose the install command matching how you downloaded Agent Monkey:

1. **Close Altium Designer** and install Agent Monkey into every supported
   Altium installation on this machine:

   - **Prebuilt GitHub Release zip** (includes `dist\`):

     ```powershell
     powershell -ExecutionPolicy Bypass -File .\install.ps1
     ```

   - **Public git clone** (`dist\` is omitted from public git; requires
     `.NET 10 SDK` and `Node.js 20+`):

     ```powershell
     powershell -ExecutionPolicy Bypass -File .\install.ps1 -FromSource
     ```

2. **Register your local AI clients** (Claude Code, Codex, Google Antigravity
   `agy`, and Gemini CLI — works with Altium open or closed):

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\install\setup-clients.ps1
   ```

3. **Start Altium Designer**, verify the server is answering, and open
   **Panels → Agent Monkey** (click the **Panels** button at the bottom-right
   corner of Altium Designer — on a fresh install the panel is not enabled by
   default):

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\status.ps1
   ```

![Agent Monkey listed under Extensions and Updates in Altium Designer](../assets/images/ui/extensions-installed.png)

*Once installed, Agent Monkey appears under **Extensions and Updates → Installed** inside Altium Designer.*

![Enabling Agent Monkey from the Altium Panels menu](../assets/images/ui/panel-enable.png)

*Click the Panels button at the bottom-right corner of Altium Designer and check Agent Monkey to show the panel after a fresh install.*

### Advanced Install, Status, and Uninstall

```powershell
# Target one specific Altium installation
.\install.ps1 -AltiumRoot 'C:\Program Files\Altium\<install-folder>'

# Build and package from source against each target installation
.\install.ps1 -FromSource

# Preview what would be installed without changing anything
.\install.ps1 -DryRun

# Remove Agent Monkey from all profiles
.\uninstall.ps1

# Also unregister MCP clients and delete %LOCALAPPDATA%\AgentMonkey\
# (token, log, stdio bridge, and saved Agent Terminal prompts/settings)
.\uninstall.ps1 -RemoveUserData
```

### Compatibility Matrix & Altium Runtimes

`dist/` holds one prebuilt package per runtime family declared in
`identity.json` (shipped in GitHub Release zips). The installer picks the right package automatically by reading
`X2.runtimeconfig.json` inside each Altium installation — never by product name
or folder name:

| Altium Release Family | Products | Host `.NET` Runtime | Package Directory | Pinned Build Host | Notes |
| --- | --- | --- | --- | --- | --- |
| **Altium Designer 24 & 25** (`24.10.1` – `25.x`) | Altium Designer, Develop, Agile, and other `.NET 6` tier editions | `.NET 6` (`net6.0-windows`) | `dist/net6.0/` | `24.10.1` | Full tool set (including live Simbeor `evaluate_impedance`, `manage_layer_stack`, and A365 cloud workspace/VCS/tasks/lifecycle/sync/authoring/releases tools); width rules use per-layer limits, `COMPONENT_CLEARANCE` omits `horizontal_gap`, `RETURN_PATH` omits `reference_net*`, drill-pair substacks fall back to `Substacks_ToString()` and omit Altium 26.12+ drill `via_type`, harness wire colors fall back to `#RRGGBB` hex, and `get_routing_context` omits Altium 26+ `target_length` and connectivity-graph paths. On AD24 (`24.10.1`), `Z_AXIS_CLEARANCE` rules and `manage_activebom` catalog writes are unavailable (`activebom_unavailable`), union enumeration uses `IPCB_BoardUnionManager.GetState_Unions`, live rule scope expression pre-checks are skipped, `vault_hrid` is empty, and Git `needs_update` defaults to `false`. |
| **Altium Designer 26** (`26.1.1` – `26.11.x`) | Altium Designer, Develop, Agile, and other `.NET 8` tier editions | `.NET 8` (`net8.0-windows`) | `dist/net8.0/` | `26.1.1` | Full tool set; adds structured drill-pair substack lists, scalar width-rule limits, `COMPONENT_CLEARANCE` `horizontal_gap`, multi-primitive DRC involvement, named harness wire colors, net `target_length`, and live connectivity-graph paths (`RETURN_PATH` omits Altium 26.12+ `reference_net*` and drill pairs omit Altium 26.12+ `via_type`). |
| **Altium Designer 26.12+** (`26.12.2+`) | Altium Designer, Develop, Agile, and other `.NET 10` tier editions | `.NET 10` (`net10.0-windows`) | `dist/net10.0/` | `26.12.2` | Full tool set; adds drill `via_type`, `RETURN_PATH` `reference_net*`, multi-board System ERC, ActiveBOM part-choice lifecycle, and harness drawn length. |

Each package is compiled against the **oldest** Altium build in its runtime
family so no binary can call an SDK member missing from that host. When a newer
Altium release exposes an optional feature, Agent Monkey uses it automatically
and notes any older-version fallback in the tool's `warnings[]` list.

Each profile installation runs all-or-nothing (profile paths come from
`System\PrefFolder.ini`) and rolls back automatically if any step fails. An
Altium that has never been started is skipped with a message: start it once,
close it, then run `install.ps1` again.

### Altium Agile, Custom Paths & Agent-Assisted Troubleshooting

If your Altium installation lives outside `C:\Program Files\Altium` (or uses a
newer Altium Designer / Agile tier name), preview detection first or target the
installation directory directly:

```powershell
# Preview every detected Altium installation and why any host would be skipped
.\install.ps1 -DryRun

# Target a custom installation folder directly (even outside Program Files or HKLM)
.\install.ps1 -AltiumRoot 'C:\Path\To\Altium'
.\status.ps1 -AltiumRoot 'C:\Path\To\Altium'
```

If an installation is skipped or unrecognized, run this read-only diagnostic
one-liner against your Altium folder (replace `<install-folder>` with the
folder containing `X2.exe`):

```powershell
$r = 'C:\Program Files\Altium\<install-folder>'; [Diagnostics.FileVersionInfo]::GetVersionInfo("$r\X2.exe") | Select-Object ProductName, FileVersion; Get-Content "$r\X2.runtimeconfig.json" -ErrorAction SilentlyContinue; Get-Content "$r\System\PrefFolder.ini" -ErrorAction SilentlyContinue
```

You can hand the output of `.\install.ps1 -DryRun`, `.\status.ps1`, and the
one-liner above directly to your AI coding agent (Claude Code, Codex,
Antigravity, or Gemini CLI) — or paste it into a GitHub issue — to quickly
diagnose skipped installations, custom install paths, or brand-new Altium tier
names.

On first install, a per-user random bearer token is created at
`%LOCALAPPDATA%\AgentMonkey\token` (locked to your Windows user account) and
kept across upgrades. `install.ps1` also installs the local `stdio` bridge at
`%LOCALAPPDATA%\AgentMonkey\bin\agent-monkey-bridge.exe`.

## Connecting AI Clients (MCP)

Register Agent Monkey with your installed AI clients (Claude Code, Codex, Google
Antigravity `agy`, and Gemini CLI — you can run `setup-clients.ps1` before or
after starting Altium):

```powershell
# Register installed clients via the local stdio bridge (recommended)
.\scripts\install\setup-clients.ps1

# Rotate the bearer token (bridge picks it up automatically, no restart needed)
.\scripts\install\setup-clients.ps1 -RotateToken

# Optional: register direct Streamable HTTP URLs instead of the stdio bridge
.\scripts\install\setup-clients.ps1 -Mode http

# Unregister all clients
.\scripts\install\setup-clients.ps1 -Remove
```

You can also run client setup from inside Altium: open the **Agent Monkey**
panel, switch to the **Setup** tab (or run `ad-agent-monkey:ShowMcpSettings`),
and click **Setup Local AI Clients** (or **Copy Stdio MCP Config** for custom
MCP clients).

![Agent Monkey Setup tab inside Altium Designer](../assets/images/ui/setup-tab.png)

*The Setup tab registers local AI clients in one click via the stdio bridge and provides copy-paste snippets for direct HTTP / Mac VM / SSH setups.*

### How Local `stdio` Mode Works (Default)

By default (`-Mode stdio`), `setup-clients.ps1` registers
`%LOCALAPPDATA%\AgentMonkey\bin\agent-monkey-bridge.exe` as a standard `stdio`
MCP server in every installed client:

- **No tokens in client config files:** The bridge reads
  `%LOCALAPPDATA%\AgentMonkey\token` directly and forwards requests to
  `http://127.0.0.1:8770/mcp`. Nothing is written into `~/.claude.json`,
  `~/.gemini/config/mcp_config.json`, or a Windows `AGENT_MONKEY_TOKEN`
  environment variable (any legacy `AGENT_MONKEY_TOKEN` variable is removed).
- **Zero-restart token rotation:** Running `-RotateToken` replaces the token
  file; the bridge retries once on HTTP `401` and keeps working.
- **Friendly error when Altium is closed:** If Altium Designer is not running,
  the bridge returns a clear JSON-RPC error asking you to start Altium instead
  of dropping the MCP server.
- **Multiple Altium instances (`8770`–`8789`):** The first Altium Designer
  window binds port `8770`, and each additional Altium window automatically
  selects the next free loopback port from `8771` through `8789` (up to 20
  concurrent instances). Each window writes its PID and port under
  `%LOCALAPPDATA%\AgentMonkey\instances\<pid>.json` and sets
  `AGENT_MONKEY_PORT=<port>` inside its embedded **Agent Terminal**, so agents
  launched inside any window automatically control that window. To connect an
  external MCP client to a secondary window, check active ports with
  `.\status.ps1` or the **Status** tab and set `AGENT_MONKEY_PORT=<port>` (or
  pass `agent-monkey-bridge.exe --port <port>`). If you explicitly set
  `AGENT_MONKEY_PORT` before starting Altium and that pinned port is already
  taken, Agent Monkey reports the conflict instead of switching ports and lets
  you click **Retry Server** in the panel.

### Direct HTTP & Mac VM / Remote SSH Tunnels

If you run your AI client on a Mac or another machine while Altium runs on
Windows, or if you prefer direct HTTP connections from scripts, see
[MCP & HTTP Transport](mcp.md) for `-Mode http`, SSH port forwarding
(`ssh -L 8770:127.0.0.1:8770`), and copy-paste client snippets (also available
on the **Setup** tab inside Altium).

### Direct Scripts (JSON API)

Every MCP tool is also callable as `POST http://127.0.0.1:8770/api/v1/ops/<name>`
with a JSON object body (an empty body means `{}`):

```powershell
$token = (Get-Content "$env:LOCALAPPDATA\AgentMonkey\token").Trim()
$headers = @{ Authorization = "Bearer $token" }

Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8770/api/v1/ops/list_projects `
  -Headers $headers -ContentType application/json -Body '{}'
```

## The Altium Panel

Open **Panels → Agent Monkey** (bottom-right Panels button in Altium) or run
`ad-agent-monkey:ShowPanel`. Five flush-left tabs start at the top of the panel,
with a compact clickable status badge (`● :8770` or `● :8771`) and `?` docs
button aligned on the right (hidden automatically when the panel is docked
narrow):

- **Terminal:** Embedded multi-tab Agent Terminal (`agy`, `claude`, `codex`, or
  `PowerShell`) with automatic project context, per-instance
  `AGENT_MONKEY_PORT`, Quick Prompts, font size (`A-`/`A+`), `Clear`, clickable
  Altium cross-probe links, and automatic reconnect/reattach. Use Altium's
  panel docking to undock or float the panel across monitors.
- **Reports:** Timestamp-sorted list of saved `.agent_monkey/reports/` files
  across open projects (with live count badge), one-click **Open** (Altium
  WebView tab, kept separate from Docs), **↗** (external browser), **Reports
  Folder**, and **Refresh**.
- **Messages:** Live stream of MCP/API tool calls (name, timing, status, errors)
  plus explicit notifications sent by agents via `post_message` (with unread
  badge and auto-focus on `focus_panel: true`), filter buttons, **Clear**, and
  per-card **Open Report**, **Show in Altium**, and **Open Document** buttons.
- **Status:** Live server status, any secondary port fallback notice and active
  Altium instances, MCP and JSON API addresses, version and PID info,
  token/bridge/settings paths (right-click any value to copy), and quick buttons
  for **Retry Server** (when not serving), **Open Log**, **Reload Terminal**,
  **Docs**, **Docs in Browser ↗**, and **Refresh**.
- **Setup:** Embedded MCP & API setup with one-click **Setup Local AI Clients**,
  **Copy Stdio MCP Config**, bridge/token status, and collapsible **Direct HTTP
  / Mac VM / Remote API Access** (reveal/copy/rotate token plus SSH tunnel and
  HTTP MCP snippets). Displays **Setup!** in bold when the bridge or token needs
  attention.

The panel never opens modal dialogs, so unattended and hidden-desktop sessions
stay unblocked.

![Agent Monkey Status tab inside Altium Designer](../assets/images/ui/status-tab.png)

*The Status tab shows the active loopback port, MCP/API/Docs URLs, Altium host version and PID, local paths, and quick buttons for logs, terminal reload, and offline docs.*

![Agent Monkey Messages tab logging live MCP calls](../assets/images/ui/messages-tab.png)

*The Messages tab logs every live MCP and JSON API call with timestamps and execution durations alongside agent notifications and filter controls.*
