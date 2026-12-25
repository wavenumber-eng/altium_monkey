# MCP Protocol & HTTP Transport

Agent Monkey runs a loopback-only HTTP server inside each running Altium Designer
process (`http://127.0.0.1:8770`, automatically falling back to `8771`–`8789`
for additional Altium windows, or pinned to the port set in `AGENT_MONKEY_PORT`).
Both the MCP endpoint and the direct JSON API go through the same typed operation
runner and Altium UI-thread queue.

## Local `stdio` Bridge (Default on Windows)

When you run `install.ps1`, Agent Monkey installs a small local bridge binary at:

```text
%LOCALAPPDATA%\AgentMonkey\bin\agent-monkey-bridge.exe
```

Running `scripts\install\setup-clients.ps1` (or clicking **Setup Local AI
Clients** on the **Setup** tab inside Altium's **Agent Monkey** panel) registers
that bridge as a standard `stdio` MCP server in Claude Code, Codex, Google
Antigravity (`agy`), and Gemini CLI.

How it works:

- Your AI client launches `agent-monkey-bridge.exe` and talks JSON-RPC over
  standard input/output.
- The bridge reads the per-user token directly from
  `%LOCALAPPDATA%\AgentMonkey\token` and forwards requests to
  `http://127.0.0.1:<port>/mcp`.
- No bearer token is written into `~/.claude.json`, `~/.gemini/config/mcp_config.json`,
  or your Windows user environment variables (`AGENT_MONKEY_TOKEN` is not needed).
- If you rotate the token (`setup-clients.ps1 -RotateToken` or **Rotate Token**
  in Altium), the bridge sees HTTP `401`, re-reads the token file once, and
  retries automatically.
- If Altium Designer is closed, the bridge returns a clear JSON-RPC error
  (`-32001`) telling the AI client to ask you to start Altium, instead of
  crashing the connection. If another Altium instance is already serving on a
  different port (for example `8771`), the error names that active port and
  shows how to target it (`AGENT_MONKEY_PORT=8771` or `--port 8771`).

You can pass `--port <port>`, `--url <http://127.0.0.1:8770/mcp>`, or
`--token-file <path>` to `agent-monkey-bridge.exe` if you run on a custom or
secondary port. Without flags, it reads `AGENT_MONKEY_PORT` (default `8770`).

## Multiple Altium Instances (`8770`–`8789`)

You can run up to 20 Altium Designer windows side by side with Agent Monkey
serving in each one:

- **Automatic port selection:** When `AGENT_MONKEY_PORT` is not set, the first
  Altium window binds `127.0.0.1:8770`, and each additional window claims the
  next free port in `8771`–`8789`. The panel's top-right badge (`● :8771`) and
  **Status** tab show which port that window bound.
- **Explicit port pinning:** If you set `AGENT_MONKEY_PORT` before launching
  Altium and that port is already occupied, Agent Monkey does not silently jump
  to another port; it reports the conflict and shows a **Retry Server** button
  in the panel.
- **Embedded Agent Terminal isolation:** Every shell or AI CLI launched inside a
  window's **Terminal** tab receives `AGENT_MONKEY_PORT=<port>` (and
  `AGENT_MONKEY_URL`) automatically, so agents running inside window 2 talk to
  window 2 without extra setup.
- **Discovering and targeting active windows from outside Altium:** Running
  instances register themselves under
  `%LOCALAPPDATA%\AgentMonkey\instances\<pid>.json` (stale entries for exited
  processes are cleaned up automatically). Run `.\status.ps1` or open the
  **Status** tab to see all active ports, then point an external client at a
  secondary window with `AGENT_MONKEY_PORT=<port>` or
  `agent-monkey-bridge.exe --port <port>`.

## Direct HTTP & Mac VM / Remote SSH Tunnel

If you run your AI client on a Mac or another machine while Altium Designer runs
on Windows (or if you prefer direct Streamable HTTP from scripts), forward port
`8770` over SSH and send the bearer token directly:

```bash
ssh -L 8770:127.0.0.1:8770 <windows-host>
```

Then point your remote MCP client to `http://127.0.0.1:8770/mcp` with the header
`Authorization: Bearer <token>`:

```json
{
  "mcpServers": {
    "agent-monkey": {
      "type": "http",
      "url": "http://127.0.0.1:8770/mcp",
      "headers": {
        "Authorization": "Bearer <token>"
      }
    }
  }
}
```

To copy the token, rotate it, or grab a ready-to-paste SSH tunnel + MCP snippet
inside Altium, open the **Agent Monkey** panel, switch to the **Setup** tab
(command `ad-agent-monkey:ShowMcpSettings`), then expand **Direct HTTP / Mac VM
/ Remote API Access**.

On Windows, you can also register local clients in direct HTTP mode instead of
the `stdio` bridge with:

```powershell
.\scripts\install\setup-clients.ps1 -Mode http
```

## Security & Resource Limits

| Control | Behavior |
| --- | --- |
| Bind address | `127.0.0.1:8770` (automatically falls back to `8771`–`8789` for additional Altium windows; or pinned to `AGENT_MONKEY_PORT`, `1024`–`65535`), bound with `ExclusiveAddressUse` |
| Unauthenticated read-only routes | `GET /health` (`agent_monkey.server_info`), `GET /llms.txt`, and `GET /docs/*` on loopback. Embedded `/views/<token>/*` and `/terminal/<pageToken>/*` routes use per-session capability tokens and nonces rather than the Bearer token |
| Authentication | `POST /mcp` and `POST /api/v1/ops/*` require `Authorization: Bearer <token>` from `%LOCALAPPDATA%\AgentMonkey\token` (minimum 32 characters, fixed-time comparison, locked to the current user's Windows SID) |
| `Host` check | Must be `127.0.0.1:<port>` or `localhost:<port>` (`403 bad_host` otherwise) |
| `Origin` check | Browser `Origin` headers are refused on API and MCP routes (`403 bad_origin`); `/views/*` and `/terminal/*` responses send `Content-Security-Policy` and `X-Frame-Options: DENY` |
| Framing limits | 16 KiB max headers, 1 MiB max body, 32 concurrent HTTP connections (upgraded terminal WebSockets release their HTTP slot), 30 s read timeout, 180 s request-handling timeout |
| UI-thread queue | Strictly serializes Altium UI-thread dispatch one operation at a time (no re-entrancy during Altium message pumps): max 4 in-flight (1 active + 3 waiting), 35 s wait behind an active operation, 20 s pickup timeout for the head item, 120 s execution timeout |
| Modal guard | While Altium has a modal dialog open, operations fail right away with `altium_busy` |

## MCP Endpoint (`POST /mcp`)

Agent Monkey implements Streamable HTTP MCP directly in `AgentMonkey.Core`
(without ASP.NET Core, which Altium's embedded .NET runtime does not include):

- **Protocol `2026-07-28`:** Stateless `server/discover`, `tools/list`, and
  `tools/call` with `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name`, and
  `params._meta` (`io.modelcontextprotocol/*`). Both `server/discover` and
  legacy `initialize` return server `instructions` covering live memory tools,
  `get_session.companion_tools.x3.available` headless workflows (`x3 drc`,
  `x3 timing`, `x3 impedance`, `x3 compile <project.PrjMbd>`,
  `x3 inspect projects|system-nets|mba`), and Multi-Board `.MbaDoc` UI-stall
  protections.
- **Initialization-based versions (`2025-11-25`, `2025-06-18`, `2025-03-26`):**
  `initialize`, `ping`, `tools/list`, and `tools/call`. Requests carrying
  `MCP-Protocol-Version` (`2025-11-25`, `2025-06-18`, `2025-03-26`) or omitting
  the header (`2025-03-26`) use the initialization-based handler.
- **Chunked transfer decoding:** Both `Content-Length` and
  `Transfer-Encoding: chunked` request bodies work up to the 1 MiB limit.
- **One JSON object per POST:** Every `POST /mcp` request returns a single
  JSON-RPC 2.0 response object (or `202 Accepted` for notifications). `GET /mcp`
  returns `405 Method Not Allowed`.
- **Tool results:** Successful tool calls return both `structuredContent` and
  JSON text in `content[0].text` (for `capture_view` and
  `manage_layer_stack(action: "render_diagram")` when `include_base64: true`,
  `content[0]` is the PNG `image` block and `content[1].text` carries the JSON
  metadata without duplicating `image_base64`). Errors the agent can act on (such as
  `altium_busy`, `project_not_open`, or `document_not_found`) return
  `isError: true` with an `agent_monkey.error` payload.

### MCP Effect Annotations

Each tool declares `x-agent-monkey-effect` in `contracts/main.tsp`, which maps
to standard MCP tool annotations (all five effects include `openWorldHint: false`
because Agent Monkey only touches the local Altium session):

| Effect | MCP Annotations | Meaning |
| --- | --- | --- |
| `read` | `readOnlyHint: true`, `openWorldHint: false` | Reads live session or design; changes nothing |
| `session` | `readOnlyHint: false`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false` | Opens or focuses a project, or zooms/selects; never edits a document |
| `add` | `readOnlyHint: false`, `destructiveHint: false`, `idempotentHint: false`, `openWorldHint: false` | Adds objects in memory (one Undo step; repeating adds again) |
| `create` | `readOnlyHint: false`, `destructiveHint: false`, `idempotentHint: true`, `openWorldHint: false` | Adds a new unsaved document to a project |
| `edit` | `readOnlyHint: false`, `destructiveHint: true`, `idempotentHint: true`, `openWorldHint: false` | Modifies or deletes design objects in memory (most document edits group into one Undo step; see tool descriptions for Altium exceptions such as PCB design rules, DRC options, and Layer Stack Manager edits via `manage_layer_stack`; `expect` prevents accidental repeats on `update_objects`) |

## Direct JSON API (`/api/v1/ops/<name>`)

Every operation is also callable via `POST /api/v1/ops/<name>` with
`Content-Type: application/json` and `Authorization: Bearer <token>`.

- All inputs and outputs are checked against TypeSpec-generated Draft 2020-12
  JSON Schemas (unknown fields fail with `invalid_input`).
- Errors return `agent_monkey.error` (`type`, `version`, `code`, `message`).

### Stable Error Codes

| Code | Meaning |
| --- | --- |
| `unauthorized` | Missing or invalid bearer token |
| `bad_host` / `bad_origin` | Non-loopback `Host` header or browser `Origin` header |
| `invalid_input` | Strict JSON or schema check failed |
| `project_not_open` | Project path is not open in this Altium session |
| `document_not_found` | Document path does not belong to an open project |
| `mba_not_open` | HTTP 409 — closed 3D Multi-Board Assembly (`.MbaDoc`) is never auto-opened; use `get_multiboard_system` for live `.MbsDoc` review or headless `x3 inspect mba` / `x3 compile` / `x3 inspect system-nets` |
| `altium_busy` | Altium has a modal dialog open; ask the user to close it |
| `altium_timeout` | UI thread did not pick up the head request within 20 s, waited over 35 s behind an active operation, or execution exceeded 120 s (inspect state before retrying) |
| `queue_full` | More than 4 operations already queued |
| `drc_deferred_hidden_desktop` | `run_drc` called with `defer_if_hidden_desktop: true` while Altium is on an inactive virtual desktop |
