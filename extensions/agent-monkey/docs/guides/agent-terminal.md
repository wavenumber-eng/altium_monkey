# Agent Terminal

Agent Monkey includes a built-in terminal right inside Altium Designer so you can run **Antigravity (`agy`)**, **Claude Code**, **Codex**, or **PowerShell** next to your open schematic and PCB without switching apps.

## Opening the Terminal

The Agent Terminal lives directly inside the unified dockable **Agent Monkey** panel alongside **Reports**, **Messages**, **Status**, and **Setup** (with a compact status indicator like `● :8770` and a `?` docs button on the right side of the tab bar when space allows):

- **Agent Monkey panel:** Open **Panels → Agent Monkey** and switch to the **Terminal** tab (selected by default).
- **Altium command:** Run `ad-agent-monkey:ShowAgentTerminal` (**Open Agent Terminal...**) to open the Agent Monkey panel straight to the **Terminal** tab.

Dock the **Agent Monkey** panel vertically along the side or horizontally along the bottom, auto-hide it, or undock and float it across monitors using Altium's built-in panel docking. Its chrome matches your active Altium theme (Dark Gray or Light Gray) while keeping a dark terminal background so ANSI colors stay crisp and easy to read.

![Agent Monkey embedded Agent Terminal welcome screen](../assets/images/ui/terminal-welcome.png)

*The embedded Agent Terminal inside the Agent Monkey panel, showing CLI availability dots, quick controls, active project status, and the compact `:8770` status indicator.*

## Launching an Agent or Shell

Across the top toolbar you will see four launch buttons:

| Button | CLI launched | Default install locations checked |
| --- | --- | --- |
| **`agy`** *(Antigravity)* | `agy.exe` / `agy.cmd` | `PATH`, `%LOCALAPPDATA%\agy\bin\agy.exe`, `%USERPROFILE%\.local\bin\agy.exe` |
| **`Claude`** *(Claude Code)* | `claude.exe` / `claude.cmd` | `PATH`, `%USERPROFILE%\.local\bin\claude.exe`, `%LOCALAPPDATA%\Programs\claude-code\claude.exe`, `%APPDATA%\npm\claude.cmd` |
| **`Codex`** | `codex.exe` / `codex.cmd` | `PATH`, `%LOCALAPPDATA%\Programs\OpenAI\Codex\bin\codex.exe`, `%USERPROFILE%\.local\bin\codex.exe`, `%APPDATA%\npm\codex.cmd` |
| **`PS`** *(PowerShell)* | `pwsh.exe` or `powershell.exe` | `PATH`, PowerShell 7, Windows PowerShell |

Each button shows a **green dot** when the tool is installed on your machine. Tools that are not installed yet stay greyed out with a tooltip showing where to put them.

Clicking any button opens a **new tab** so you can run multiple agents or PowerShell shells side by side (up to 8 live sessions at once). Background tabs keep running while you switch between them, and each tab has a status dot and a **×** button to close it and stop its process.

![Multiple concurrent agent sessions in Agent Terminal](../assets/images/ui/terminal-multi-session.png)

*Multiple live CLI sessions (Codex and Antigravity) running side by side inside the Agent Terminal tab strip.*

Every session starts inside the folder of your currently focused Altium project (or your user profile folder when no project is open).

## Startup Context, Quick Prompts, and Permissions

Two checkboxes and a **Prompts** button in the toolbar control how agent CLIs launch and give you one-click reusable prompts:

- **Context (ON by default):** Tells the agent your Altium Designer version, focused project path, any other open projects in your workspace (including `.PrjMbd` multi-board projects), active document, current selection count, active local MCP endpoints, `/llms.txt` URL, and your startup system prompt. For Claude Code, this context is passed as `--append-system-prompt` along with a short opening message so Claude responds right away in interactive mode.
- **Prompts:** Opens a compact two-tab drawer:
  - **Quick Prompts:** Ships with 12 categorized one-click engineering prompts across **Review** (**First-Principles Review**, **Review Delta & Triage**, **Multi-Board System Audit**), **Schematic & Power** (**Power Tree Map**, **IC Pinout & Strap Audit**, **Bus Cap & Pull-Ups**, **Decoupling & Ratings**), **PCB & SI** (**Sch-PCB Sync & DRC**, **Impedance & Stackup Audit**, **Return Path, EMI & ESD**), and **BOM & Release** (**BOM & Stock Check**, **DFM, Silk & 3D DFA**). Click a chip to send straight into the active tab, **`Shift+Click`** to insert it without pressing Enter (so you can add extra scope first), or click with no tab open to copy it to the clipboard. Every built-in prompt produces an Altium Monkey (Monkey Kit) HTML report saved with a timestamped filename under `<project_dir>/.agent_monkey/reports/` (preserved in the **Reports** tab and compared against prior runs). Use **+ Add Custom Quick Prompt** to save your own reusable prompts.
  - **System Prompt:** Lets you edit and save custom startup instructions (with the full launch prompt preview tucked inside a collapsible toggle so it stays out of the way) or reset back to defaults. Everything is saved in `%LOCALAPPDATA%\AgentMonkey\terminal-settings.json`.
- **Yolo (ON by default):** Passes the CLI's auto-approve flag (`--yolo` for `codex`, `--dangerously-skip-permissions` for `agy` and `claude`) so live Altium workflows run smoothly without repeated approval prompts. Uncheck it if you prefer manual per-tool confirmation (your choice is remembered across reloads).

![Agent Terminal Quick Prompts drawer and custom prompt editor](../assets/images/ui/terminal-quick-prompts.png)

*The Quick Prompts drawer showing the 12 built-in engineering prompts and the expandable custom quick prompt form.*

## Automatic Tool `PATH` Discovery & Multi-Instance Environment

Every Agent Terminal tab automatically exports both `AGENT_MONKEY_PORT` (for example `8770`, or `8771` in a second Altium window) and `AGENT_MONKEY_URL` (for example `http://127.0.0.1:8771`). Because the local MCP bridge (`agent-monkey-bridge.exe`) reads `AGENT_MONKEY_PORT`, any AI agent or script launched inside a window's Agent Terminal automatically connects to **that specific Altium instance** — even when several Altium Designer windows are open side by side (`8770`–`8789`).

Agent Terminal also prepends any discovered local CLI tool directories to `PATH` (without duplicating existing entries):
- `AGENT_MONKEY_EXTRA_PATH` (`;`-separated directories) and `extra_path_dirs` in `%LOCALAPPDATA%\AgentMonkey\terminal-settings.json`
- Optional companion CLI tools if present (`X3_EXE` or sibling Altium extension folders shipping `x3.exe`)
- Existing user CLI folders (`%LOCALAPPDATA%\x3\bin`, `%LOCALAPPDATA%\AgentMonkey\bin`, `%USERPROFILE%\.local\bin`, `%USERPROFILE%\.cargo\bin`)

## Keyboard Shortcuts & Toolbar Actions

- **`Ctrl+Shift+C`** — Copy selected terminal text to the clipboard.
- **`Ctrl+Shift+V`** (or **Paste** button) — Paste clipboard text into the running agent or shell.
- **`Ctrl+C`** (or **Ctrl+C** button) — Copies when text is selected; otherwise sends an interrupt (`ETX`) directly to the running process.
- **`Clear`** — Clears the active tab's scrollback buffer.
- **`A-` / `A+`** — Adjusts terminal font size (`9–22 px`, remembered across reloads) so narrow docked panels stay readable.
- **Restart** — Stops the active tab's process and launches a fresh session in the same tab.
- **Reattach (`N`)** — Appears automatically when one or more live ConPTY sessions are running detached in the background (for example after reloading the panel). Click to reattach them with full scrollback; `Shift+Click` to stop them.

## Session Persistence & Automatic Recovery

Agent Terminal is designed to survive long idle sessions, sleep/wake cycles, and layout changes without losing running agents:

- **Persistent tab switches & docking:** Switching between **Terminal**, **Reports**, **Messages**, **Status**, and **Setup** (or docking/floating the panel) keeps the embedded browser and live ConPTY processes intact instead of tearing them down.
- **Automatic reconnect with delta replay:** If a WebSocket drops while idle or during Windows sleep/wake, the tab automatically reconnects with exponential backoff and replays only the missed output bytes (`?since=<offset>`) without duplicating existing terminal text.
- **Auto-reattach, Retry Server, and Reload fallback:** Reloading the docked **Terminal** tab automatically reattaches detached live sessions. If the local server failed to start (for example, an explicitly pinned `AGENT_MONKEY_PORT` was already in use), the Terminal tab explains the exact reason and shows a **Retry Server** button so you can start it without restarting Altium. If the server is running but Altium's embedded `WebAppHost` browser is unavailable, Agent Terminal shows **Reload Terminal** alongside **Open Agent Terminal in Browser**.
- **Cancelled-quit protection:** Closing Altium's main window while a modal dialog (such as *"Save changes?"*) is open — and then clicking **Cancel** — keeps the loopback server and running terminal tabs alive instead of tearing them down prematurely.

## Clickable Cross-Probe Links

Agent Terminal turns design references in agent output into clickable links that jump straight into Altium Designer — no copy-pasting needed:

### Auto-detected Plain Text
- **Component designators:** `R2`, `U14`, `C5`, `U1A`, `TP5`, `FB1` — opens the schematic (or open PCB), selects the part, and zooms in close.
- **Component + pin / pad:** `U14.12`, `U14.RESET`, `J3-4` — zooms straight onto that schematic pin or PCB pad.
- **Altium documents:** `Power.SchDoc`, `MainBoard.PcbDoc`, `Parts.SchLib`, `Parts.PcbLib`, `System.MbsDoc`, `Fab.OutJob`, `Board.BomDoc` — opens or focuses the document tab.
- **Altium projects:** `MainBoard.PrjPcb`, `System.PrjMbd` — focuses that open project.
- **HTML reports & docs:** `http://127.0.0.1:8770/views/...`, `http://127.0.0.1:8770/docs/...`, `http://127.0.0.1:8770/llms.txt`, and `.agent_monkey/reports/*.html` paths — opens inside Altium's embedded WebView tab.

### Explicit `altium://` Links
Use explicit links whenever you want to be exact about the view or target:

| Link | What it does |
| --- | --- |
| `altium://R2` or `altium://ref/R2` | Zoom to `R2` (schematic first, then open PCB). |
| `altium://sch/R2` | Zoom to `R2` on its schematic sheet. |
| `altium://pcb/R2` | Zoom to `R2` on the PCB (opens the project's `.PcbDoc` if needed). |
| `altium://refs/U1,C1,C2,R4` | Select and frame a whole subcircuit group together in one view. |
| `altium://pin/U14/12` | Zoom straight onto pin or pad `12` of `U14`. |
| `altium://net/SPI1_SCK` | Highlight all objects on net `SPI1_SCK`. |
| `altium://doc/Power.SchDoc` | Open or focus `Power.SchDoc` (closed `.MbaDoc` 3D assemblies and `.IntLib` files are safely guarded). |
| `altium://project/MainBoard.PrjPcb` | Focus `MainBoard.PrjPcb`. |
| `altium://symbol/Parts.SchLib/STM32H7` | Open `Parts.SchLib` and select symbol `STM32H7`. |
| `altium://footprint/Parts.PcbLib/QFN-48` | Open `Parts.PcbLib` and select footprint `QFN-48`. |

## Machine-Readable Agent Guide (`/llms.txt`)

Agent Monkey serves a standard **`/llms.txt`** file at `http://127.0.0.1:8770/llms.txt` (and `/docs/llms.txt`) with zero authentication on loopback. It gives any AI agent a fast, plain-text summary of live MCP tools, first-principles design review habits, clickable link syntax, WebView report options, and safety reminders. The default Agent Terminal startup prompt points directly to `/llms.txt`, `/docs/guides/agent-tips.html`, and `get_agent_guide`.

## How It Works Under the Hood

- **Windows ConPTY + Job Objects:** Each terminal runs in a real Windows Pseudo Console (Windows 10 1809+) with `bInheritHandles = false` so child agents never inherit Altium's open `.SchDoc`/`.PcbDoc` file handles or listening sockets. Every child process is placed in a kill-on-close Job Object, so closing Altium leaves zero stray background processes behind.
- **Offline `xterm.js`:** The terminal UI uses locally bundled `xterm.js` and `FitAddon` assets served from Agent Monkey's own loopback server on `127.0.0.1:<port>` with zero external CDN calls.
- **Local-only security:** WebSocket connections require a loopback `Host`, an exact `Origin: http://127.0.0.1:<port>`, and a per-session 128-bit random nonce in `Sec-WebSocket-Protocol`, and allow only one attached client per session at a time (up to 8 concurrent sessions) with bounded per-client output buffering so a stalled browser view never blocks a running agent process.
