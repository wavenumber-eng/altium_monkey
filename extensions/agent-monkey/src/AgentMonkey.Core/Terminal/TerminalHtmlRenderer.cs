using System;
using System.Globalization;
using System.Text;
using System.Text.Json;

namespace AgentMonkey.Core.Terminal;

/// <summary>
/// Builds the self-contained, Altium-themed <c>xterm.js</c> Agent Terminal page served
/// over loopback at <c>http://127.0.0.1:&lt;port&gt;/terminal/&lt;token&gt;/index.html</c>.
/// All assets are vendored locally — zero external CDN or network requests at runtime.
/// </summary>
public static class TerminalHtmlRenderer
{
    public static string BuildContentSecurityPolicy(int port)
    {
        string p = port.ToString(CultureInfo.InvariantCulture);
        return "default-src 'self' 'unsafe-inline'; " +
            "connect-src ws://127.0.0.1:" + p + " http://127.0.0.1:" + p + "; " +
            "object-src 'none'; " +
            "frame-ancestors 'none'";
    }

    public static byte[] RenderIndexHtml(string pageToken, string controlNonce, int port, string initialTheme)
    {
        string theme = string.Equals(initialTheme, "light", StringComparison.OrdinalIgnoreCase) ? "light" : "dark";
        string basePath = "/terminal/" + pageToken;
        string configJson = JsonSerializer.Serialize(new
        {
            port,
            basePath,
            nonce = controlNonce,
            theme,
        });

        var html = new StringBuilder(16384);
        html.Append("<!DOCTYPE html>\n");
        html.Append("<html lang=\"en\" data-theme=\"").Append(theme).Append("\">\n");
        html.Append("<head>\n");
        html.Append("<meta charset=\"utf-8\">\n");
        html.Append("<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n");
        html.Append("<title>Agent Monkey — Agent Terminal</title>\n");
        html.Append("<link rel=\"stylesheet\" href=\"").Append(basePath).Append("/assets/xterm.css\">\n");
        html.Append("<style>\n");
        html.Append(Css);
        html.Append("\n</style>\n");
        html.Append("</head>\n");
        html.Append("<body>\n");
        html.Append(BodyMarkup);
        html.Append("<script>window.__AM_TERM_CFG__=").Append(configJson).Append(";</script>\n");
        html.Append("<script src=\"").Append(basePath).Append("/assets/xterm.min.js\"></script>\n");
        html.Append("<script src=\"").Append(basePath).Append("/assets/addon-fit.min.js\"></script>\n");
        html.Append("<script>\n");
        html.Append(ClientScript);
        html.Append("\n</script>\n");
        html.Append("</body>\n");
        html.Append("</html>\n");
        return Encoding.UTF8.GetBytes(html.ToString());
    }

    private const string Css = """
:root {
  --bg-chrome: #333636;
  --bg-surface: #3B3D3D;
  --bg-hover: #4A4D4E;
  --bg-active: #52677D;
  --border: #4D5152;
  --text: #ECEFF1;
  --text-muted: #B0B6BC;
  --accent: #52677D;
  --accent-border: #6E89A6;
  --dot-ok: #4AC26B;
  --dot-off: #7B8185;
  --warn-text: #F2B84B;
  --term-bg: #1A1C1E;
}
html[data-theme="light"] {
  --bg-chrome: #ECEEEF;
  --bg-surface: #F5F5F5;
  --bg-hover: #E1E5E8;
  --bg-active: #3B6E9C;
  --border: #C8CDD2;
  --text: #1F2328;
  --text-muted: #59636E;
  --accent: #3B6E9C;
  --accent-border: #2C567C;
  --dot-ok: #1A7F37;
  --dot-off: #9CA3AF;
  --warn-text: #9A6700;
  --term-bg: #1A1C1E;
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  width: 100%;
  height: 100%;
  overflow: hidden;
  background: var(--bg-chrome);
  color: var(--text);
  font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
  font-size: 12.5px;
}
.am-app {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
}
.am-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  padding: 4px 6px;
  background: var(--bg-chrome);
  border-bottom: 1px solid var(--border);
  user-select: none;
}
.am-group {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 3px;
}
.am-sep {
  width: 1px;
  height: 15px;
  background: var(--border);
  margin: 0 2px;
}
.am-spacer {
  flex: 1 1 auto;
}
@media (max-width: 560px) {
  .am-sep, .am-spacer {
    display: none;
  }
}
.am-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 6px;
  border: 1px solid var(--border);
  border-radius: 0;
  background: var(--bg-surface);
  color: var(--text);
  font: inherit;
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
  line-height: 1.3;
  white-space: nowrap;
}
.am-btn:hover:not(:disabled) {
  background: var(--bg-hover);
}
.am-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.am-btn.is-active {
  background: var(--bg-active);
  border-color: var(--accent-border);
  color: #FFFFFF;
}
.am-ico {
  width: 12px;
  height: 12px;
  flex: 0 0 auto;
  display: inline-block;
}
.am-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--dot-off);
  flex: 0 0 auto;
}
.am-dot.ok {
  background: var(--dot-ok);
}
.am-dot.is-hidden {
  display: none;
}
.am-check {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 2px 4px;
  border-radius: 0;
  cursor: pointer;
  color: var(--text);
  font-size: 11px;
  white-space: nowrap;
}
.am-check input {
  margin: 0;
  cursor: pointer;
}
.am-check.warn {
  color: var(--warn-text);
}
.am-statusbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 2px 8px;
  background: var(--bg-surface);
  border-bottom: 1px solid var(--border);
  color: var(--text-muted);
  font-size: 11px;
  white-space: nowrap;
  overflow: hidden;
}
.am-status-left, .am-status-right {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}
.am-status-left {
  flex: 1 1 55%;
}
.am-status-right {
  flex: 0 1 45%;
  text-align: right;
}
.am-prompt-drawer {
  display: none;
  flex-direction: column;
  gap: 6px;
  padding: 6px 8px;
  background: var(--bg-chrome);
  border-bottom: 1px solid var(--border);
  max-height: 44vh;
  overflow-y: auto;
}
.am-prompt-drawer.is-open {
  display: flex;
}
.am-drawer-tabs {
  display: flex;
  align-items: center;
  gap: 4px;
  border-bottom: 1px solid var(--border);
  padding-bottom: 4px;
}
.am-drawer-tab {
  padding: 2px 8px;
  border: 1px solid var(--border);
  border-radius: 0;
  background: var(--bg-surface);
  color: var(--text-muted);
  font: inherit;
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
}
.am-drawer-tab.is-active {
  background: var(--bg-active);
  border-color: var(--accent-border);
  color: #FFFFFF;
}
.am-drawer-pane {
  display: none;
  flex-direction: column;
  gap: 5px;
}
.am-drawer-pane.is-active {
  display: flex;
}
.am-qp-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.am-qp-group {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.am-qp-group-label {
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.05em;
  text-transform: uppercase;
  color: var(--text-muted);
}
.am-qp-group-row {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.am-qp-chip {
  display: inline-flex;
  align-items: center;
  border: 1px solid var(--border);
  background: var(--bg-surface);
  max-width: 100%;
}
.am-qp-run {
  border: none;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: 11px;
  font-weight: 500;
  padding: 3px 7px;
  cursor: pointer;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.am-qp-run:hover {
  background: var(--bg-hover);
}
.am-qp-del {
  border: none;
  border-left: 1px solid var(--border);
  background: transparent;
  color: var(--text-muted);
  font-size: 11px;
  padding: 3px 5px;
  cursor: pointer;
}
.am-qp-del:hover {
  background: var(--bg-hover);
  color: #FF938A;
}
.am-collapse {
  border: 1px solid var(--border);
  background: var(--bg-surface);
  padding: 3px 6px;
}
.am-collapse > summary {
  cursor: pointer;
  font-size: 11px;
  color: var(--text-muted);
  user-select: none;
}
.am-collapse[open] > summary {
  color: var(--text);
  margin-bottom: 5px;
}
.am-qp-form {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.am-input {
  width: 100%;
  padding: 4px 6px;
  border: 1px solid var(--border);
  border-radius: 0;
  background: var(--bg-chrome);
  color: var(--text);
  font: inherit;
  font-size: 11.5px;
}
.am-prompt-meta {
  color: var(--text-muted);
  font-size: 10.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  margin-left: auto;
}
.am-prompt-editor {
  width: 100%;
  min-height: 54px;
  max-height: 150px;
  resize: vertical;
  padding: 5px 7px;
  border: 1px solid var(--border);
  border-radius: 0;
  background: var(--bg-surface);
  color: var(--text);
  font-family: "Cascadia Mono", "Consolas", monospace;
  font-size: 11.5px;
  line-height: 1.35;
}
.am-prompt-preview {
  padding: 4px 6px;
  color: var(--text-muted);
  font-size: 11px;
  line-height: 1.35;
  max-height: 90px;
  overflow-y: auto;
  word-break: break-word;
}
.am-prompt-actions {
  display: flex;
  align-items: center;
  gap: 5px;
}
.am-prompt-msg {
  color: var(--text-muted);
  font-size: 11px;
  margin-left: 4px;
}
.am-dot.custom {
  background: var(--warn-text);
}
.am-tabbar {
  display: none;
  align-items: center;
  gap: 3px;
  padding: 4px 8px 0 8px;
  background: var(--bg-chrome);
  border-bottom: 1px solid var(--border);
  overflow-x: auto;
  user-select: none;
}
.am-tabbar.has-tabs {
  display: flex;
}
.am-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 8px;
  border: 1px solid var(--border);
  border-bottom: none;
  border-radius: 4px 4px 0 0;
  background: var(--bg-surface);
  color: var(--text-muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  white-space: nowrap;
  max-width: 210px;
}
.am-tab:hover {
  background: var(--bg-hover);
  color: var(--text);
}
.am-tab.is-active {
  background: var(--term-bg);
  border-color: var(--accent-border);
  color: #ECEFF1;
  font-weight: 500;
}
.am-tab-label {
  overflow: hidden;
  text-overflow: ellipsis;
}
.am-tab-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--dot-off);
  flex: 0 0 auto;
}
.am-tab-dot.running {
  background: var(--dot-ok);
}
.am-tab-dot.starting {
  background: var(--warn-text);
}
.am-tab-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  margin-left: 2px;
  padding: 0;
  border: none;
  border-radius: 3px;
  background: transparent;
  color: inherit;
  opacity: 0.7;
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
}
.am-tab-close:hover {
  opacity: 1;
  background: rgba(255, 255, 255, 0.14);
}
.am-term-wrap {
  position: relative;
  flex: 1 1 auto;
  min-height: 0;
  background: var(--term-bg);
  padding: 6px 8px 4px 8px;
}
.am-term-panes {
  position: relative;
  width: 100%;
  height: 100%;
}
.am-term-pane {
  display: none;
  width: 100%;
  height: 100%;
}
.am-term-pane.is-active {
  display: block;
}
.am-term-empty {
  display: flex;
  flex-direction: column;
  justify-content: flex-start;
  height: 100%;
  overflow-y: auto;
  gap: 6px;
  padding: 12px 10px;
  color: #9AA4AE;
  font-family: "Cascadia Mono", "Consolas", monospace;
  font-size: 12.5px;
  line-height: 1.45;
}
.am-term-empty-warn {
  color: #DAAA3F;
  border-left: 2px solid #DAAA3F;
  padding-left: 8px;
  margin-top: 2px;
}
.am-term-empty.is-hidden {
  display: none;
}
.am-term-empty-title {
  color: #F0A400;
  font-weight: 600;
}
.am-term-monkey {
  margin: 0 0 6px 0;
  padding: 0;
  color: #F0A400;
  text-shadow: 0 0 12px rgba(240, 164, 0, 0.35);
  font-family: "Cascadia Mono", "Consolas", monospace;
  font-size: 9px;
  line-height: 1.05;
  letter-spacing: 0;
  user-select: none;
}
.xterm {
  height: 100%;
}
""";

    private const string BodyMarkup = """
<div class="am-app">
  <div class="am-toolbar" role="toolbar" aria-label="Agent Terminal controls">
    <div class="am-group" id="cli-buttons">
      <button type="button" class="am-btn" data-cli="agy" title="Open a new Antigravity CLI (agy) tab">
        <span class="am-dot" data-dot="agy"></span>
        <svg class="am-ico" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8 1.5L13.8 13.5H11.1L9.8 10.6H6.2L4.9 13.5H2.2L8 1.5Z" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/><circle cx="8" cy="7.4" r="1.4" fill="currentColor"/></svg>
        <span>agy</span>
      </button>
      <button type="button" class="am-btn" data-cli="claude" title="Open a new Claude Code tab">
        <span class="am-dot" data-dot="claude"></span>
        <svg class="am-ico" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M8 1.5V14.5M1.5 8H14.5M3.4 3.4L12.6 12.6M12.6 3.4L3.4 12.6" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>
        <span>Claude</span>
      </button>
      <button type="button" class="am-btn" data-cli="codex" title="Open a new OpenAI Codex CLI tab">
        <span class="am-dot" data-dot="codex"></span>
        <svg class="am-ico" viewBox="0 0 16 16" fill="none" aria-hidden="true"><polygon points="8,1.5 13.6,4.75 13.6,11.25 8,14.5 2.4,11.25 2.4,4.75" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/><circle cx="8" cy="8" r="2.2" stroke="currentColor" stroke-width="1.3"/></svg>
        <span>Codex</span>
      </button>
      <button type="button" class="am-btn" data-cli="shell" title="Open a new PowerShell tab in the active Altium project folder">
        <span class="am-dot" data-dot="shell"></span>
        <svg class="am-ico" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M3 4.5L7 8L3 11.5M8.5 11.5H13.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
        <span>PS</span>
      </button>
      <button type="button" class="am-btn" id="btn-prompt" title="Open Quick Prompts and Startup System Prompt settings">
        <span class="am-dot is-hidden" id="prompt-dot"></span><span>Prompts</span>
      </button>
    </div>

    <div class="am-sep" aria-hidden="true"></div>

    <div class="am-group">
      <label class="am-check" title="Pass active Altium workspace projects, active document, selection count, local MCP endpoints, and your startup system prompt">
        <input type="checkbox" id="opt-context" checked>
        <span>Context</span>
      </label>
      <label class="am-check warn" title="Auto-approve agent tool calls without prompting (--yolo for Codex, --dangerously-skip-permissions for agy and Claude; on by default, uncheck to prompt)">
        <input type="checkbox" id="opt-yolo" checked>
        <span>Yolo</span>
      </label>
    </div>

    <div class="am-spacer"></div>

    <div class="am-group">
      <button type="button" class="am-btn" id="btn-detached" style="display:none" title="Reattach or stop detached background terminal sessions">Detached (0)</button>
      <button type="button" class="am-btn" id="btn-interrupt" title="Send Ctrl+C interrupt to the active tab">Ctrl+C</button>
      <button type="button" class="am-btn" id="btn-paste" title="Paste clipboard text into the active tab (Ctrl+Shift+V)">Paste</button>
      <button type="button" class="am-btn" id="btn-clear" title="Clear terminal scrollback in the active tab">Clear</button>
      <button type="button" class="am-btn" id="btn-font-dec" title="Decrease terminal font size">A-</button>
      <button type="button" class="am-btn" id="btn-font-inc" title="Increase terminal font size">A+</button>
      <button type="button" class="am-btn" id="btn-restart" title="Restart the active tab">Restart</button>
    </div>
  </div>

  <div class="am-statusbar">
    <span class="am-status-left" id="status-left">Ready — click agy, Claude, Codex, or PS above to open a tab.</span>
    <span class="am-status-right" id="status-right"></span>
  </div>

  <div class="am-prompt-drawer" id="prompt-drawer" aria-label="Quick prompts and startup system prompt">
    <div class="am-drawer-tabs">
      <button type="button" class="am-drawer-tab is-active" id="dtab-quick" data-dtab="quick">Quick Prompts</button>
      <button type="button" class="am-drawer-tab" id="dtab-system" data-dtab="system">System Prompt</button>
      <span class="am-spacer"></span>
      <button type="button" class="am-btn" id="btn-prompt-close" title="Close drawer">×</button>
    </div>

    <div class="am-drawer-pane is-active" id="dpane-quick">
      <div class="am-qp-list" id="qp-list"></div>
      <details class="am-collapse" id="qp-add-details">
        <summary>+ Add Custom Quick Prompt</summary>
        <div class="am-qp-form">
          <input type="text" class="am-input" id="qp-new-title" maxlength="80" placeholder="Short label (e.g. Thermal & Derating Audit)">
          <textarea class="am-prompt-editor" id="qp-new-body" rows="2" spellcheck="false" placeholder="Prompt text sent into the active terminal when clicked..."></textarea>
          <div class="am-prompt-actions">
            <button type="button" class="am-btn" id="btn-qp-add">Save Quick Prompt</button>
            <span class="am-prompt-msg" id="qp-msg"></span>
          </div>
        </div>
      </details>
    </div>

    <div class="am-drawer-pane" id="dpane-system">
      <div class="am-prompt-meta" id="prompt-meta" style="margin-left:0;">Default instructions</div>
      <textarea class="am-prompt-editor" id="prompt-editor" rows="3" spellcheck="false" placeholder="Custom instructions appended after live Altium workspace context..."></textarea>
      <div class="am-prompt-actions">
        <button type="button" class="am-btn" id="btn-prompt-save">Save</button>
        <button type="button" class="am-btn" id="btn-prompt-reset">Reset Default</button>
        <span class="am-prompt-msg" id="prompt-msg"></span>
      </div>
      <details class="am-collapse" id="prompt-preview-details">
        <summary>Preview full launch prompt (live context + instructions)</summary>
        <div class="am-prompt-preview" id="prompt-preview"></div>
      </details>
    </div>
  </div>

  <div class="am-tabbar" id="tab-bar" role="tablist" aria-label="Open terminal tabs"></div>

  <div class="am-term-wrap" id="term-wrap">
    <div class="am-term-empty" id="term-empty">
      <pre class="am-term-monkey" aria-hidden="true">          ▓▓▓▓▓▓▓▓▓▓
        ▓▓▓▓▓▓▓▓▓▓▓▓▓▓
      ▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓
    ▓▓▓▓░░░░░░▓▓░░░░░░▓▓▓▓
░░░░▓▓░░░░░░░░░░░░░░░░░░▓▓░░░░
░░░░▓▓░░████░░░░░░████░░▓▓░░░░
  ░░▓▓░░  ██░░░░░░  ██░░▓▓░░
    ▓▓░░░░░░░░░░░░░░░░░░▓▓
      ▓▓░░░░░░░░░░░░░░▓▓
        ▓▓▓▓░░░░░░▓▓▓▓
            ▓▓▓▓▓▓        ░░
          ▓▓▓▓▓▓▓▓▓▓      ▓▓
          ▓▓▓▓▓▓▓▓▓▓    ▓▓▓▓
        ▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓
        ▓▓▓▓░░▓▓░░▓▓▓▓</pre>
      <div class="am-term-empty-title">Agent Monkey — Embedded Agent Terminal</div>
      <div>Click agy, Claude, Codex, or PS above to open a tab (green dot = installed).</div>
      <div class="am-term-empty-warn" id="term-no-agent-hint" style="display:none">No AI coding CLI (agy, Claude Code, or Codex) detected on PATH. Install one — or add its bin folder to extra_path_dirs in terminal-settings.json — and use PS meanwhile.</div>
      <div>Open Prompts for one-click engineering prompts (Power Tree, Bus Cap &amp; Pull-Ups, Reviews) or startup prompt settings.</div>
      <div>Shortcuts: Ctrl+Shift+C copy · Ctrl+Shift+V paste · Ctrl+C interrupt (when no text selected) · A-/A+ font size.</div>
    </div>
    <div class="am-term-panes" id="term-panes"></div>
  </div>
</div>
""";

    private const string ClientScript = """
(function () {
  var cfg = window.__AM_TERM_CFG__ || {};
  var basePath = cfg.basePath || "";
  var controlNonce = cfg.nonce || "";
  var port = cfg.port || 8770;
  var params = new URLSearchParams(window.location.search || "");
  var isPopout = params.get("popout") === "1";

  var statusLeft = document.getElementById("status-left");
  var statusRight = document.getElementById("status-right");
  var optContext = document.getElementById("opt-context");
  if (optContext) {
    try {
      var savedCtx = localStorage.getItem("am-term-context");
      if (savedCtx === "0") optContext.checked = false;
      else if (savedCtx === "1") optContext.checked = true;
    } catch (e) {}
    optContext.addEventListener("change", function () {
      try { localStorage.setItem("am-term-context", optContext.checked ? "1" : "0"); } catch (e) {}
    });
  }
  var optYolo = document.getElementById("opt-yolo");
  if (optYolo) {
    try {
      var savedYolo = localStorage.getItem("am-term-yolo");
      if (savedYolo === "0") optYolo.checked = false;
      else if (savedYolo === "1") optYolo.checked = true;
    } catch (e) {}
    optYolo.addEventListener("change", function () {
      try { localStorage.setItem("am-term-yolo", optYolo.checked ? "1" : "0"); } catch (e) {}
    });
  }
  var termFontSize = 13;
  try {
    var savedFont = parseInt(localStorage.getItem("am-term-font-size") || "", 10);
    if (!isNaN(savedFont) && savedFont >= 9 && savedFont <= 22) termFontSize = savedFont;
  } catch (e) {}
  var btnPrompt = document.getElementById("btn-prompt");
  var promptDot = document.getElementById("prompt-dot");
  var promptDrawer = document.getElementById("prompt-drawer");
  var promptMeta = document.getElementById("prompt-meta");
  var promptEditor = document.getElementById("prompt-editor");
  var promptPreview = document.getElementById("prompt-preview");
  var promptMsg = document.getElementById("prompt-msg");
  var btnPromptSave = document.getElementById("btn-prompt-save");
  var btnPromptReset = document.getElementById("btn-prompt-reset");
  var btnPromptClose = document.getElementById("btn-prompt-close");
  var qpList = document.getElementById("qp-list");
  var qpAddDetails = document.getElementById("qp-add-details");
  var qpNewTitle = document.getElementById("qp-new-title");
  var qpNewBody = document.getElementById("qp-new-body");
  var btnQpAdd = document.getElementById("btn-qp-add");
  var qpMsg = document.getElementById("qp-msg");
  var promptPreviewDetails = document.getElementById("prompt-preview-details");
  var btnDetached = document.getElementById("btn-detached");
  var btnInterrupt = document.getElementById("btn-interrupt");
  var btnPaste = document.getElementById("btn-paste");
  var btnClear = document.getElementById("btn-clear");
  var btnFontDec = document.getElementById("btn-font-dec");
  var btnFontInc = document.getElementById("btn-font-inc");
  var btnRestart = document.getElementById("btn-restart");
  var tabBar = document.getElementById("tab-bar");
  var termWrap = document.getElementById("term-wrap");
  var termEmpty = document.getElementById("term-empty");
  var termNoAgentHint = document.getElementById("term-no-agent-hint");
  var termPanes = document.getElementById("term-panes");

  var cliLabels = {
    agy: "Antigravity",
    claude: "Claude Code",
    codex: "Codex",
    shell: "PowerShell"
  };

  var xtermTheme = {
    background: "#1A1C1E",
    foreground: "#E6E9EC",
    cursor: "#79B8FF",
    selectionBackground: "rgba(82, 103, 125, 0.55)",
    black: "#212529",
    red: "#F47067",
    green: "#57AB5A",
    yellow: "#C69026",
    blue: "#539BF5",
    magenta: "#B083F0",
    cyan: "#39C5CF",
    white: "#CDD9E5",
    brightBlack: "#768390",
    brightRed: "#FF938A",
    brightGreen: "#6BC46D",
    brightYellow: "#DAAA3F",
    brightBlue: "#6CB6FF",
    brightMagenta: "#DCBDFB",
    brightCyan: "#56D4DD",
    brightWhite: "#FFFFFF"
  };

  var tabs = [];
  var activeTabId = null;
  var nextTabSeq = 0;
  var cliSeq = {};
  var installedMap = {};
  var detachedSessions = [];
  var promptState = {
    defaultText: "",
    savedText: "",
    liveContext: "",
    settingsPath: "",
    isCustom: false,
    dirty: false
  };

  function getActiveTab() {
    for (var i = 0; i < tabs.length; i++) {
      if (tabs[i].id === activeTabId) return tabs[i];
    }
    return null;
  }

  function updatePromptPreview() {
    if (!promptPreview) return;
    if (optContext && !optContext.checked) {
      promptPreview.textContent = "Altium Context is unchecked — CLI will start without an orientation or system prompt.";
      return;
    }
    var edited = promptEditor ? promptEditor.value.trim() : "";
    var instructions = edited || promptState.defaultText || "";
    var combined = [promptState.liveContext, instructions].filter(Boolean).join(" ");
    promptPreview.textContent = "Launch prompt preview: " + combined;
  }

  function applyPromptInfo(info, forceEditorSync) {
    if (!info) return;
    promptState.defaultText = info.default_system_prompt || "";
    promptState.savedText = info.effective_system_prompt || promptState.defaultText;
    promptState.liveContext = info.live_context_preview || "";
    promptState.settingsPath = info.settings_path || "";
    promptState.isCustom = !!info.is_custom;
    if (promptEditor && (forceEditorSync || !promptState.dirty)) {
      promptEditor.value = promptState.savedText;
      promptState.dirty = false;
    }
    if (promptDot) {
      promptDot.classList.toggle("custom", promptState.isCustom);
      promptDot.classList.toggle("is-hidden", !promptState.isCustom);
    }
    if (promptMeta) {
      var label = promptState.isCustom ? "Customized" : "Default";
      var fullMeta = promptState.settingsPath
        ? (label + " · " + promptState.settingsPath)
        : label;
      promptMeta.textContent = fullMeta;
      promptMeta.title = fullMeta;
    }
    updatePromptPreview();
  }

  function savePrompt(resetToDefault) {
    var payload = resetToDefault
      ? { reset: true }
      : { system_prompt: promptEditor ? promptEditor.value : "" };
    if (promptMsg) promptMsg.textContent = "Saving...";
    return apiFetch("/prompt", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    }).then(function (res) {
      promptState.dirty = false;
      applyPromptInfo(res.prompt, true);
      if (promptMsg) {
        promptMsg.textContent = resetToDefault ? "Reset to default." : "Saved for next launch.";
      }
    }).catch(function (err) {
      if (promptMsg) promptMsg.textContent = "Save failed: " + err.message;
    });
  }

  function setStatus(left, right) {
    if (left !== undefined && statusLeft) {
      statusLeft.textContent = left;
      statusLeft.title = left;
    }
    if (right !== undefined && statusRight) {
      statusRight.textContent = right;
      statusRight.title = right;
    }
  }

  function setTabStatus(tab, state, text) {
    if (!tab) return;
    tab.state = state;
    tab.statusText = text;
    if (tab.dotEl) {
      tab.dotEl.className = "am-tab-dot" + (state ? (" " + state) : "");
    }
    if (tab.id === activeTabId && text) {
      setStatus(text);
    }
  }

  function sendJson(tab, obj) {
    if (tab && tab.ws && tab.ws.readyState === WebSocket.OPEN) {
      tab.ws.send(JSON.stringify(obj));
      return true;
    }
    return false;
  }

  function sendInput(tab, text) {
    if (!tab || !text) return;
    if (!tab.ws || tab.ws.readyState !== WebSocket.OPEN) {
      if (!tab.exited && !tab.closed && !tab.reattachDisabled && tab.sessionId) {
        scheduleReconnect(tab, 0);
      }
      return;
    }
    var CHUNK = 8192;
    var i = 0;
    while (i < text.length) {
      var end = Math.min(text.length, i + CHUNK);
      // Avoid splitting a UTF-16 surrogate pair across chunk boundaries.
      if (end < text.length) {
        var code = text.charCodeAt(end - 1);
        if (code >= 0xD800 && code <= 0xDBFF) {
          end -= 1;
        }
      }
      if (end <= i) end = Math.min(text.length, i + 2);
      if (!sendJson(tab, { type: "input", data: text.slice(i, end) })) {
        break;
      }
      i = end;
    }
  }

  function canMeasureTermWrap() {
    if (document.hidden) return false;
    if (!termWrap || termWrap.offsetParent === null) return false;
    return termWrap.clientWidth >= 80 && termWrap.clientHeight >= 40;
  }

  function safeFitTab(tab) {
    if (!tab || !tab.fitAddon || !canMeasureTermWrap()) return false;
    if (!tab.paneEl || tab.paneEl.offsetParent === null) return false;
    try {
      tab.fitAddon.fit();
      return true;
    } catch (e) {
      return false;
    }
  }

  function sendResize(tab, force) {
    var target = tab || getActiveTab();
    if (!target || !safeFitTab(target)) return;
    if (!target.term || target.term.cols < 10 || target.term.rows < 3) return;
    if (!force && target.lastCols === target.term.cols && target.lastRows === target.term.rows) return;
    if (sendJson(target, { type: "resize", cols: target.term.cols, rows: target.term.rows })) {
      target.lastCols = target.term.cols;
      target.lastRows = target.term.rows;
    }
  }

  function apiFetch(path, options) {
    var opts = options || {};
    opts.headers = Object.assign({ "X-Terminal-Nonce": controlNonce }, opts.headers || {});
    return fetch(basePath + path, opts).then(function (res) {
      return res.text().then(function (raw) {
        var data = null;
        if (raw) {
          try { data = JSON.parse(raw); } catch (e) {}
        }
        if (!res.ok) {
          var err = new Error((data && data.message) || ("HTTP " + res.status));
          err.status = res.status;
          err.code = data && data.code ? data.code : "";
          throw err;
        }
        return data || {};
      });
    });
  }

  function writeClipboard(text) {
    if (!text) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).catch(function () {});
      return;
    }
    try {
      var ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    } catch (e) {}
  }

  function pasteFromClipboard(tab) {
    var target = tab || getActiveTab();
    if (!target) return;
    if (!navigator.clipboard || !navigator.clipboard.readText) {
      setStatus("Clipboard read is unavailable in this browser view; use Shift+Insert or right-click paste.");
      return;
    }
    navigator.clipboard.readText().then(function (text) {
      if (text) {
        sendInput(target, text);
      }
      target.term.focus();
    }).catch(function () {
      setStatus("Clipboard paste blocked; focus the terminal and press Shift+Insert.");
    });
  }

  function syncChrome() {
    var hasTabs = tabs.length > 0;
    if (tabBar) tabBar.classList.toggle("has-tabs", hasTabs);
    if (termEmpty) termEmpty.classList.toggle("is-hidden", hasTabs);
    var active = getActiveTab();
    if (btnInterrupt) btnInterrupt.disabled = !active;
    if (btnPaste) btnPaste.disabled = !active;
    if (btnClear) btnClear.disabled = !active;
    if (btnRestart) btnRestart.disabled = !active;
    document.querySelectorAll("[data-cli]").forEach(function (btn) {
      btn.classList.toggle("is-active", !!(active && btn.getAttribute("data-cli") === active.cliId));
    });
    if (!active) {
      setStatus("Ready — click any agent CLI or PowerShell above to open a tab.");
    } else if (active.statusText) {
      setStatus(active.statusText);
    }
  }

  function adjustFontSize(delta) {
    var next = Math.max(9, Math.min(22, termFontSize + delta));
    if (next === termFontSize) return;
    termFontSize = next;
    try { localStorage.setItem("am-term-font-size", String(termFontSize)); } catch (e) {}
    for (var i = 0; i < tabs.length; i++) {
      if (tabs[i].term) {
        tabs[i].term.options.fontSize = termFontSize;
      }
    }
    sendResize(getActiveTab(), true);
    setStatus("Terminal font size: " + termFontSize + "px");
  }

  function clearTabTimers(tab) {
    if (!tab) return;
    if (tab.reconnectTimer) { clearTimeout(tab.reconnectTimer); tab.reconnectTimer = null; }
    if (tab.pongTimer) { clearTimeout(tab.pongTimer); tab.pongTimer = null; }
  }

  function closeTabSocketOnly(tab) {
    clearTabTimers(tab);
    if (tab && tab.ws) {
      var old = tab.ws;
      tab.ws = null;
      try { old.onclose = null; old.onerror = null; old.onmessage = null; old.close(); } catch (e) {}
    }
  }

  function updateDetachedButton() {
    if (!btnDetached) return;
    if (detachedSessions.length > 0) {
      btnDetached.style.display = "";
      btnDetached.textContent = "Reattach (" + detachedSessions.length + ")";
      btnDetached.title = "Reattach " + detachedSessions.length + " detached background terminal session(s) (Shift+Click to stop them)";
    } else {
      btnDetached.style.display = "none";
    }
  }

  function activateTab(tabId) {
    activeTabId = tabId;
    var active = null;
    for (var i = 0; i < tabs.length; i++) {
      var t = tabs[i];
      var isCur = t.id === tabId;
      t.tabEl.classList.toggle("is-active", isCur);
      t.tabEl.setAttribute("aria-selected", isCur ? "true" : "false");
      t.paneEl.classList.toggle("is-active", isCur);
      if (isCur) active = t;
    }
    syncChrome();
    if (active) {
      setTimeout(function () {
        sendResize(active);
        active.term.focus();
      }, 20);
    }
  }

  function createTab(cliId) {
    nextTabSeq += 1;
    var key = cliId || "shell";
    cliSeq[key] = (cliSeq[key] || 0) + 1;
    var baseLabel = cliLabels[key] || key;
    var label = baseLabel + " " + cliSeq[key];
    var tabId = "tab-" + nextTabSeq;

    var tabEl = document.createElement("div");
    tabEl.className = "am-tab";
    tabEl.setAttribute("role", "tab");
    tabEl.setAttribute("tabindex", "0");
    tabEl.setAttribute("data-tab-id", tabId);

    var dotEl = document.createElement("span");
    dotEl.className = "am-tab-dot starting";

    var labelEl = document.createElement("span");
    labelEl.className = "am-tab-label";
    labelEl.textContent = label;

    var closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "am-tab-close";
    closeBtn.title = "Close tab and stop process";
    closeBtn.setAttribute("aria-label", "Close " + label);
    closeBtn.textContent = "×";

    tabEl.appendChild(dotEl);
    tabEl.appendChild(labelEl);
    tabEl.appendChild(closeBtn);
    if (tabBar) tabBar.appendChild(tabEl);

    var paneEl = document.createElement("div");
    paneEl.className = "am-term-pane";
    if (termPanes) termPanes.appendChild(paneEl);

    var term = new window.Terminal({
      cursorBlink: true,
      fontSize: termFontSize,
      lineHeight: 1.18,
      fontFamily: "'Cascadia Mono', 'Consolas', 'Courier New', monospace",
      scrollback: 5000,
      convertEol: false,
      theme: xtermTheme
    });
    var fitAddon = new window.FitAddon.FitAddon();
    term.loadAddon(fitAddon);
    term.open(paneEl);

    var tab = {
      id: tabId,
      cliId: key,
      label: label,
      sessionId: null,
      cwd: "",
      state: "starting",
      statusText: "Starting " + label + "...",
      tabEl: tabEl,
      dotEl: dotEl,
      paneEl: paneEl,
      term: term,
      fitAddon: fitAddon,
      ws: null,
      attachmentId: 0,
      receivedBytes: 0,
      exited: false,
      closed: false,
      reattachDisabled: false,
      probeInFlight: false,
      launchSeq: 0,
      reconnectTimer: null,
      reconnectAttempt: 0,
      pongTimer: null,
      lastCols: 0,
      lastRows: 0
    };

    term.attachCustomKeyEventHandler(function (ev) {
      if (ev.type !== "keydown") return true;
      var k = (ev.key || "").toLowerCase();
      if (ev.ctrlKey && ev.shiftKey && !ev.altKey && k === "c") {
        if (term.hasSelection()) {
          writeClipboard(term.getSelection());
        }
        return false;
      }
      if (ev.ctrlKey && ev.shiftKey && !ev.altKey && k === "v") {
        pasteFromClipboard(tab);
        return false;
      }
      if (ev.ctrlKey && !ev.shiftKey && !ev.altKey && k === "c") {
        if (term.hasSelection()) {
          writeClipboard(term.getSelection());
          term.clearSelection();
          return false;
        }
        sendJson(tab, { type: "interrupt" });
        return false;
      }
      return true;
    });

    term.onData(function (data) {
      sendInput(tab, data);
    });

    registerAltiumLinkProvider(term);

    tabEl.addEventListener("click", function () {
      activateTab(tab.id);
    });
    tabEl.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        activateTab(tab.id);
      }
    });
    closeBtn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      closeTab(tab.id, true);
    });

    tabs.push(tab);
    activateTab(tab.id);
    return tab;
  }

  function probeAltium(payload, label) {
    setStatus("Cross-probing " + label + " in Altium...");
    apiFetch("/probe", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    }).then(function (res) {
      setStatus((res && res.summary) ? res.summary : ("Cross-probed " + label));
    }).catch(function (err) {
      setStatus("Cross-probe failed: " + err.message);
    });
  }

  function registerAltiumLinkProvider(term) {
    if (!term || typeof term.registerLinkProvider !== "function") return;
    var explicitRe = /altium:\/\/(?:(refs|sch|pcb|pin|symbol|footprint|project|doc|net|ref)\/)?([A-Za-z0-9_.+\-\/\\,:%]+)/g;
    var localUrlRe = new RegExp("https?:\\/\\/(?:127\\.0\\.0\\.1|localhost):" + port + "\\/(?:views|docs)\\/[^\\s\"'<>`\\)\\]]+|https?:\\/\\/(?:127\\.0\\.0\\.1|localhost):" + port + "\\/llms\\.txt", "gi");
    var reportPathRe = /(?:[A-Za-z]:[\\/][^\s"'<>`()\[\]]*?)?\.agent_monkey[\\/]reports[\\/][A-Za-z0-9_.+\-\\/]+\.html?/gi;
    var projRe = /(?:[A-Za-z]:[\\/][^\s"'<>`()\[\]]*?[\\/])?[A-Za-z0-9_.\-\/\\]+\.(?:PrjPcb|PrjMbd)\b/gi;
    var docRe = /(?:[A-Za-z]:[\\/][^\s"'<>`()\[\]]*?[\\/])?[A-Za-z0-9_.\-\/\\]+\.(?:SchDoc|PcbDoc|SchLib|PcbLib|MbsDoc|OutJob|BomDoc)\b/gi;
    var pinDotRe = /\b((?:FB|TP|SW|RN|LED|TVS|ESD|BT|MH|FL|CN|CON|VR|CR|IC|MOD|[RCLUQDJPFYKT])[1-9][0-9]{0,3}[A-Z]?)\.([A-Za-z]{0,2}[0-9]{1,4}|EP|SHIELD|TAB|NC|GND|VCC|VDD|VSS|SDA|SCL|TX|RX|RST|RESET|CS|CLK|SCK|MISO|MOSI|EN|SW|FB|VIN|VOUT)\b/g;
    var pinDashRe = /\b((?:FB|TP|SW|RN|LED|TVS|ESD|BT|MH|FL|CN|CON|VR|CR|IC|MOD|[RCLUQDJPFYKT])[1-9][0-9]{0,3}[A-Z]?)-([0-9]{1,4})\b/g;
    var refRe = /\b((?:FB|TP|SW|RN|LED|TVS|ESD|BT|MH|FL|CN|CON|VR|CR|IC|MOD|[RCLUQDJPFYKT])[1-9][0-9]{0,3}[A-Z]?)\b/g;

    function trimTrailingPunct(str) {
      return (str || "").replace(/[),.;:]+$/, "");
    }

    function safeDecode(str) {
      try { return decodeURIComponent(str); } catch (e) { return str; }
    }

    term.registerLinkProvider({
      provideLinks: function (bufferLineNumber, callback) {
        var line = term.buffer && term.buffer.active ? term.buffer.active.getLine(bufferLineNumber - 1) : null;
        if (!line) {
          callback(undefined);
          return;
        }
        var text = line.translateToString(true);
        if (!text) {
          callback(undefined);
          return;
        }

        var links = [];
        var occupied = [];
        function isOccupied(start, end) {
          for (var i = 0; i < occupied.length; i++) {
            if (start < occupied[i][1] && end > occupied[i][0]) return true;
          }
          return false;
        }
        function addLink(start, end, hoverText, onActivate) {
          if (end <= start || isOccupied(start, end)) return;
          occupied.push([start, end]);
          links.push({
            range: { start: { x: start + 1, y: bufferLineNumber }, end: { x: end, y: bufferLineNumber } },
            text: text.slice(start, end),
            activate: onActivate,
            hover: function () { setStatus(hoverText); }
          });
        }

        var m;
        // 1. Explicit altium:// links
        explicitRe.lastIndex = 0;
        while ((m = explicitRe.exec(text)) !== null) {
          var full = m[0];
          var kind = (m[1] || "ref").toLowerCase();
          var rawTarget = trimTrailingPunct(m[2] || "");
          if (!rawTarget) continue;
          var start = m.index;
          var end = start + full.length - (m[2].length - rawTarget.length);
          var decoded = safeDecode(rawTarget);
          (function (k, t, s, e) {
            if (k === "net") {
              addLink(s, e, "Click to highlight net " + t + " in Altium", function () {
                probeAltium({ net: t }, "net " + t);
              });
            } else if (k === "doc") {
              addLink(s, e, "Click to open " + t + " in Altium", function () {
                probeAltium({ document_path: t }, t);
              });
            } else if (k === "project") {
              addLink(s, e, "Click to focus project " + t + " in Altium", function () {
                probeAltium({ project_path: t }, "project " + t);
              });
            } else if (k === "sch" || k === "pcb") {
              var viewLabel = k === "sch" ? "schematic" : "PCB";
              addLink(s, e, "Click to zoom to " + t + " on " + viewLabel, function () {
                probeAltium({ designator: t, target_kind: k }, t + " (" + viewLabel + ")");
              });
            } else if (k === "refs") {
              var list = t.split(",").map(function (x) { return x.trim(); }).filter(Boolean);
              if (list.length > 0) {
                addLink(s, e, "Click to zoom to " + list.join(", ") + " in Altium", function () {
                  probeAltium({ designators: list }, list.join(", "));
                });
              }
            } else if (k === "pin") {
              var slash = t.indexOf("/");
              if (slash > 0 && slash < t.length - 1) {
                var desPart = t.slice(0, slash);
                var pinPart = t.slice(slash + 1);
                addLink(s, e, "Click to zoom to pin " + desPart + "." + pinPart + " in Altium", function () {
                  probeAltium({ designator: desPart, pin: pinPart }, desPart + "." + pinPart);
                });
              }
            } else if (k === "symbol" || k === "footprint") {
              var idx = t.indexOf("/");
              if (idx > 0 && idx < t.length - 1) {
                var libPart = t.slice(0, idx);
                var itemPart = t.slice(idx + 1);
                var isSym = k === "symbol";
                addLink(s, e, "Click to open " + k + " " + itemPart + " in " + libPart, function () {
                  probeAltium({ library_path: libPart, library_item: itemPart, library_is_symbol: isSym }, itemPart);
                });
              }
            } else {
              addLink(s, e, "Click to zoom to " + t + " in Altium", function () {
                probeAltium({ designator: t }, t);
              });
            }
          })(kind, decoded, start, end);
        }

        // 2. Local Agent Monkey /views/, /docs/, and /llms.txt URLs
        localUrlRe.lastIndex = 0;
        while ((m = localUrlRe.exec(text)) !== null) {
          var urlStr = trimTrailingPunct(m[0]);
          var uStart = m.index;
          var uEnd = uStart + urlStr.length;
          (function (u, s, e) {
            addLink(s, e, "Click to open " + u + " inside Altium WebView", function () {
              probeAltium({ report_url: u }, u);
            });
          })(urlStr, uStart, uEnd);
        }

        // 3. Saved .agent_monkey/reports/*.html paths
        reportPathRe.lastIndex = 0;
        while ((m = reportPathRe.exec(text)) !== null) {
          var rep = trimTrailingPunct(m[0]);
          var rStart = m.index;
          var rEnd = rStart + rep.length;
          (function (p, s, e) {
            addLink(s, e, "Click to open report " + p + " in Altium WebView", function () {
              probeAltium({ report_url: p }, p);
            });
          })(rep, rStart, rEnd);
        }

        // 4. Altium project files (.PrjPcb, .PrjMbd)
        projRe.lastIndex = 0;
        while ((m = projRe.exec(text)) !== null) {
          var proj = m[0];
          var pStart = m.index;
          var pEnd = pStart + proj.length;
          (function (p, s, e) {
            addLink(s, e, "Click to focus project " + p + " in Altium", function () {
              probeAltium({ project_path: p }, p);
            });
          })(proj, pStart, pEnd);
        }

        // 5. Altium document files (.SchDoc, .PcbDoc, .SchLib, .PcbLib, .MbsDoc, .OutJob, .BomDoc)
        docRe.lastIndex = 0;
        while ((m = docRe.exec(text)) !== null) {
          var docName = m[0];
          var dStart = m.index;
          var dEnd = dStart + docName.length;
          (function (d, s, e) {
            addLink(s, e, "Click to open " + d + " in Altium", function () {
              probeAltium({ document_path: d }, d);
            });
          })(docName, dStart, dEnd);
        }

        // 6. Component + pin/pad (U14.12, U14.RESET, J3-4)
        pinDotRe.lastIndex = 0;
        while ((m = pinDotRe.exec(text)) !== null) {
          var pdDes = m[1];
          var pdPin = m[2];
          var pdStart = m.index;
          var pdEnd = pdStart + m[0].length;
          var pdPrev = pdStart > 0 ? text.charAt(pdStart - 1) : "";
          var pdNext = pdEnd < text.length ? text.charAt(pdEnd) : "";
          if (pdPrev && /[A-Za-z0-9_\/\\.\-:]/.test(pdPrev)) continue;
          if (pdNext && /[A-Za-z0-9_\/\\.\-]/.test(pdNext)) continue;
          (function (d, p, s, e) {
            addLink(s, e, "Click to zoom to pin " + d + "." + p + " in Altium", function () {
              probeAltium({ designator: d, pin: p }, d + "." + p);
            });
          })(pdDes, pdPin, pdStart, pdEnd);
        }

        pinDashRe.lastIndex = 0;
        while ((m = pinDashRe.exec(text)) !== null) {
          var pshDes = m[1];
          var pshPin = m[2];
          var pshStart = m.index;
          var pshEnd = pshStart + m[0].length;
          var pshPrev = pshStart > 0 ? text.charAt(pshStart - 1) : "";
          var pshNext = pshEnd < text.length ? text.charAt(pshEnd) : "";
          if (pshPrev && /[A-Za-z0-9_\/\\.\-:]/.test(pshPrev)) continue;
          if (pshNext && /[A-Za-z0-9_\/\\.\-]/.test(pshNext)) continue;
          (function (d, p, s, e) {
            addLink(s, e, "Click to zoom to pin " + d + "." + p + " in Altium", function () {
              probeAltium({ designator: d, pin: p }, d + "-" + p);
            });
          })(pshDes, pshPin, pshStart, pshEnd);
        }

        // 7. Plain component designators (R2, U14, U1A, TP5, ...)
        refRe.lastIndex = 0;
        while ((m = refRe.exec(text)) !== null) {
          var des = m[1];
          var s = m.index;
          var e = s + des.length;
          if (isOccupied(s, e)) continue;
          var prev = s > 0 ? text.charAt(s - 1) : "";
          var next = e < text.length ? text.charAt(e) : "";
          var next2 = e + 1 < text.length ? text.charAt(e + 1) : "";
          if (prev && /[A-Za-z0-9_\/\\.\-:]/.test(prev)) continue;
          if (next && /[A-Za-z0-9_\/\\\-]/.test(next)) continue;
          if (next === "." && next2 && !/\s/.test(next2)) continue;
          (function (d, startIdx, endIdx) {
            addLink(startIdx, endIdx, "Click to zoom to " + d + " in Altium", function () {
              probeAltium({ designator: d }, d);
            });
          })(des, s, e);
        }

        callback(links.length > 0 ? links : undefined);
      }
    });
  }

  function closeTab(tabId, stopBackend) {
    var idx = -1;
    for (var i = 0; i < tabs.length; i++) {
      if (tabs[i].id === tabId) {
        idx = i;
        break;
      }
    }
    if (idx < 0) return;
    var tab = tabs[idx];
    tab.closed = true;
    tab.launchSeq += 1;
    tabs.splice(idx, 1);

    closeTabSocketOnly(tab);
    if (stopBackend && tab.sessionId) {
      apiFetch("/sessions/" + encodeURIComponent(tab.sessionId) + "/stop", {
        method: "POST"
      }).catch(function () {});
    }

    try { tab.term.dispose(); } catch (e) {}
    if (tab.tabEl && tab.tabEl.parentNode) tab.tabEl.parentNode.removeChild(tab.tabEl);
    if (tab.paneEl && tab.paneEl.parentNode) tab.paneEl.parentNode.removeChild(tab.paneEl);

    if (activeTabId === tabId) {
      if (tabs.length > 0) {
        var nextIdx = Math.min(idx, tabs.length - 1);
        activateTab(tabs[nextIdx].id);
      } else {
        activeTabId = null;
        syncChrome();
      }
    } else {
      syncChrome();
    }
  }

  function scheduleReconnect(tab, delayOverrideMs) {
    if (!tab || tab.closed || tab.exited || tab.reattachDisabled || tab.probeInFlight || !tab.sessionId) return;
    if (tab.ws && (tab.ws.readyState === WebSocket.OPEN || tab.ws.readyState === WebSocket.CONNECTING)) return;
    if (tab.reconnectTimer) {
      if (delayOverrideMs !== 0) return;
      clearTimeout(tab.reconnectTimer);
      tab.reconnectTimer = null;
    }
    var delays = [500, 1000, 2000, 4000, 8000];
    var delay = typeof delayOverrideMs === "number"
      ? delayOverrideMs
      : delays[Math.min(tab.reconnectAttempt, delays.length - 1)];
    tab.reconnectAttempt += 1;
    setTabStatus(tab, "starting", tab.label + " disconnected — reconnecting...");
    tab.reconnectTimer = setTimeout(function () {
      tab.reconnectTimer = null;
      if (tab.closed || tab.exited || tab.reattachDisabled || tab.probeInFlight || !tab.sessionId) return;
      if (tab.ws && (tab.ws.readyState === WebSocket.OPEN || tab.ws.readyState === WebSocket.CONNECTING)) return;
      tab.probeInFlight = true;
      apiFetch("/sessions/" + encodeURIComponent(tab.sessionId)).then(function (info) {
        tab.probeInFlight = false;
        if (tab.closed || tab.reattachDisabled) return;
        if (tab.ws && (tab.ws.readyState === WebSocket.OPEN || tab.ws.readyState === WebSocket.CONNECTING)) return;
        var takeoverSelf = false;
        if (info.attached) {
          if (tab.attachmentId && info.attachment_id === tab.attachmentId) {
            takeoverSelf = true;
          } else {
            tab.reattachDisabled = true;
            setTabStatus(tab, "", tab.label + " is attached in another window.");
            return;
          }
        }
        attachWebSocketToTab(tab, info.session_id, info.nonce, info.cli, info.cwd, {
          since: tab.receivedBytes,
          takeover: takeoverSelf
        });
      }).catch(function (err) {
        tab.probeInFlight = false;
        if (tab.closed) return;
        if (err && (err.status === 404 || err.status === 403)) {
          tab.reattachDisabled = true;
          var why = err.status === 403
            ? "Server restarted — reopen or reload the Agent Terminal."
            : "Session ended on server — click Restart to start a new one.";
          setTabStatus(tab, "", tab.label + ": " + why);
          return;
        }
        scheduleReconnect(tab);
      });
    }, delay);
  }

  function attachWebSocketToTab(tab, sessionId, sessionNonce, cliId, cwd, opts) {
    if (!tab || tab.closed) return;
    closeTabSocketOnly(tab);
    tab.sessionId = sessionId;
    tab.cliId = cliId || tab.cliId;
    tab.cwd = cwd || "";
    tab.reattachDisabled = false;

    var q = [];
    if (opts && opts.takeover) q.push("takeover=1");
    if (opts && typeof opts.since === "number" && opts.since >= 0) q.push("since=" + Math.floor(opts.since));
    var wsUrl = "ws://127.0.0.1:" + port + "/terminal/" + encodeURIComponent(sessionId) + "/ws" + (q.length ? ("?" + q.join("&")) : "");
    var socket = new WebSocket(wsUrl, ["am-pty", "nonce." + sessionNonce]);
    socket.binaryType = "arraybuffer";
    tab.ws = socket;

    socket.onopen = function () {
      if (tab.ws !== socket || tab.closed) return;
      tab.reconnectAttempt = 0;
      tab.lastCols = 0;
      tab.lastRows = 0;
      setTabStatus(tab, "running", "Running " + tab.label + (tab.cwd ? " in " + tab.cwd : ""));
      if (tab.id === activeTabId) {
        sendResize(tab, true);
        tab.term.focus();
      }
      if (detachedSessions.length > 0) {
        refreshStatus();
      }
    };

    socket.onmessage = function (ev) {
      if (tab.ws !== socket || tab.closed) return;
      if (tab.pongTimer) { clearTimeout(tab.pongTimer); tab.pongTimer = null; }
      if (ev.data instanceof ArrayBuffer) {
        tab.receivedBytes += ev.data.byteLength;
        tab.term.write(new Uint8Array(ev.data));
      } else if (typeof ev.data === "string") {
        try {
          var msg = JSON.parse(ev.data);
          if (msg.type === "sync") {
            if (msg.reset) tab.term.reset();
            tab.receivedBytes = typeof msg.offset === "number" ? msg.offset : 0;
            if (typeof msg.attachment_id === "number") tab.attachmentId = msg.attachment_id;
          } else if (msg.type === "pong") {
            // heartbeat acknowledged
          } else if (msg.type === "exit") {
            tab.exited = true;
            clearTabTimers(tab);
            tab.term.writeln("\r\n\x1b[90m[process exited with code " + msg.code + "]\x1b[0m");
            setTabStatus(tab, "", tab.label + " exited (" + msg.code + ") — click Restart or close tab.");
          } else if (msg.type === "error" && msg.message) {
            tab.term.writeln("\r\n\x1b[31m[" + msg.message + "]\x1b[0m");
          }
        } catch (e) {}
      }
    };

    socket.onerror = function () {
      if (tab.ws !== socket || tab.closed) return;
      setTabStatus(tab, "starting", tab.label + ": connection interrupted...");
    };

    socket.onclose = function (ev) {
      if (tab.ws === socket) {
        tab.ws = null;
        if (tab.pongTimer) { clearTimeout(tab.pongTimer); tab.pongTimer = null; }
        if (tab.closed || tab.exited) return;
        if (!tab.reattachDisabled && tab.sessionId) {
          scheduleReconnect(tab);
        } else {
          var detail = (ev && ev.reason) ? ev.reason : ("code " + ((ev && ev.code) || 1006));
          setTabStatus(tab, "", tab.label + " disconnected (" + detail + ")");
        }
      }
    };
  }

  function launchIntoTab(tab, replaceSessionId) {
    var seq = ++tab.launchSeq;
    safeFitTab(tab);
    tab.exited = false;
    tab.attachmentId = 0;
    tab.receivedBytes = 0;
    tab.reattachDisabled = false;
    tab.reconnectAttempt = 0;
    setTabStatus(tab, "starting", "Starting " + tab.label + "...");

    var bodyPayload = {
      cli: tab.cliId,
      auto_context: !!(optContext && optContext.checked),
      yolo: !!(optYolo && optYolo.checked),
      cols: (tab.term && tab.term.cols >= 10) ? tab.term.cols : 120,
      rows: (tab.term && tab.term.rows >= 3) ? tab.term.rows : 32,
      replace_session_id: replaceSessionId || null
    };
    if (promptEditor && promptState.dirty) {
      bodyPayload.system_prompt = promptEditor.value;
    }

    apiFetch("/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(bodyPayload)
    }).then(function (res) {
      if (tab.closed || tab.launchSeq !== seq) {
        if (res && res.session_id) {
          apiFetch("/sessions/" + encodeURIComponent(res.session_id) + "/stop", { method: "POST" }).catch(function () {});
        }
        return;
      }
      attachWebSocketToTab(tab, res.session_id, res.nonce, res.cli, res.cwd);
    }).catch(function (err) {
      if (tab.closed || tab.launchSeq !== seq) return;
      tab.term.writeln("\x1b[31mFailed to start " + tab.label + ": " + err.message + "\x1b[0m");
      setTabStatus(tab, "", "Start failed: " + err.message);
      refreshStatus();
    });
  }

  function startNewTab(cliId) {
    if (!installedMap[cliId]) {
      return;
    }
    var tab = createTab(cliId);
    launchIntoTab(tab, null);
  }

  function restartActiveTab() {
    var active = getActiveTab();
    if (!active) {
      return;
    }
    var oldSessionId = active.sessionId;
    closeTabSocketOnly(active);
    active.sessionId = null;
    active.term.reset();
    launchIntoTab(active, oldSessionId);
  }

  var resizeTimer = null;
  if (typeof ResizeObserver !== "undefined" && termWrap) {
    var ro = new ResizeObserver(function () {
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(function () { sendResize(); }, 100);
    });
    ro.observe(termWrap);
  } else {
    window.addEventListener("resize", function () {
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(function () { sendResize(); }, 100);
    });
  }

  function refreshStatus() {
    return apiFetch("/status").then(function (data) {
      if (data.theme === "light" || data.theme === "dark") {
        document.documentElement.setAttribute("data-theme", data.theme);
      }
      var clis = data.clis || [];
      clis.forEach(function (cli) {
        installedMap[cli.id] = !!cli.installed;
        var btn = document.querySelector('[data-cli="' + cli.id + '"]');
        var dot = document.querySelector('[data-dot="' + cli.id + '"]');
        if (dot) dot.classList.toggle("ok", !!cli.installed);
        if (btn) {
          btn.disabled = !cli.installed;
          btn.title = cli.installed
            ? ("Open a new " + cli.label + " tab (" + cli.executable_path + ")")
            : ("Not installed — " + cli.install_hint);
        }
      });
      if (termNoAgentHint) {
        var anyAgentCli = !!(installedMap.agy || installedMap.claude || installedMap.codex);
        termNoAgentHint.style.display = anyAgentCli ? "none" : "";
      }

      var ctx = data.context || {};
      var eps = (ctx.endpoints || []).map(function (e) { return e.name; }).join(", ");
      var openProjects = ctx.open_projects || [];
      var rightParts = [];
      if (ctx.project_name) {
        var extraCount = Math.max(0, openProjects.length - 1);
        rightParts.push(extraCount > 0 ? (ctx.project_name + " (+" + extraCount + " open)") : ctx.project_name);
      } else if (openProjects.length > 0) {
        rightParts.push(openProjects.length + " workspace project" + (openProjects.length === 1 ? "" : "s"));
      }
      if (eps) rightParts.push("MCP: " + eps);
      setStatus(undefined, rightParts.join(" · "));
      if (data.prompt) {
        applyPromptInfo(data.prompt, false);
      }
      if (data.quick_prompts) {
        renderQuickPrompts(data.quick_prompts);
      }
      var allSessions = data.sessions || [];
      detachedSessions = allSessions.filter(function (s) {
        if (s.attached || s.exited) return false;
        for (var i = 0; i < tabs.length; i++) {
          if (!tabs[i].closed && tabs[i].sessionId === s.session_id) return false;
        }
        return true;
      });
      updateDetachedButton();
      return data;
    }).catch(function (err) {
      setStatus("Could not load terminal status: " + err.message);
      return null;
    });
  }

  function setDrawerTab(name) {
    document.querySelectorAll("[data-dtab]").forEach(function (btn) {
      btn.classList.toggle("is-active", btn.getAttribute("data-dtab") === name);
    });
    var qPane = document.getElementById("dpane-quick");
    var sPane = document.getElementById("dpane-system");
    if (qPane) qPane.classList.toggle("is-active", name === "quick");
    if (sPane) sPane.classList.toggle("is-active", name === "system");
    setTimeout(function () { sendResize(); }, 40);
  }

  function closePromptDrawer() {
    if (promptDrawer) promptDrawer.classList.remove("is-open");
    if (btnPrompt) btnPrompt.classList.remove("is-active");
    var active = getActiveTab();
    if (active) active.term.focus();
    setTimeout(function () { sendResize(); }, 60);
  }

  function renderQuickPrompts(items) {
    if (!qpList) return;
    qpList.innerHTML = "";
    var groupOrder = [];
    var groups = {};
    (items || []).forEach(function (item) {
      var cat = (item && item.category) ? item.category : (item && item.is_built_in ? "General" : "Custom");
      if (!groups[cat]) {
        groups[cat] = [];
        groupOrder.push(cat);
      }
      groups[cat].push(item);
    });

    groupOrder.forEach(function (cat) {
      var groupEl = document.createElement("div");
      groupEl.className = "am-qp-group";

      var labelEl = document.createElement("div");
      labelEl.className = "am-qp-group-label";
      labelEl.textContent = cat;
      groupEl.appendChild(labelEl);

      var rowEl = document.createElement("div");
      rowEl.className = "am-qp-group-row";

      groups[cat].forEach(function (item) {
        var chip = document.createElement("div");
        chip.className = "am-qp-chip";

        var runBtn = document.createElement("button");
        runBtn.type = "button";
        runBtn.className = "am-qp-run";
        runBtn.textContent = item.title || "Prompt";
        runBtn.title = (item.prompt || "") + "\n\nClick to send · Shift+Click to insert without Enter";
        runBtn.addEventListener("click", function (ev) {
          var active = getActiveTab();
          if (active && active.cliId === "shell") {
            writeClipboard(item.prompt || "");
            setStatus("Active tab is PowerShell — copied '" + (item.title || "Prompt") + "' to clipboard. Switch to an agent tab (agy/Claude/Codex) to run.");
            return;
          }
          if (active && active.ws && active.ws.readyState === WebSocket.OPEN) {
            if (ev && ev.shiftKey) {
              sendInput(active, (item.prompt || "") + " ");
              setStatus("Inserted quick prompt (press Enter to run): " + (item.title || "Prompt"));
            } else {
              sendInput(active, (item.prompt || "") + "\r");
              setStatus("Sent quick prompt: " + (item.title || "Prompt"));
            }
            closePromptDrawer();
          } else {
            writeClipboard(item.prompt || "");
            setStatus("No active agent tab — copied '" + (item.title || "Prompt") + "' to clipboard. Launch agy, Claude, or Codex first.");
          }
        });
        chip.appendChild(runBtn);

        if (!item.is_built_in && item.id) {
          var delBtn = document.createElement("button");
          delBtn.type = "button";
          delBtn.className = "am-qp-del";
          delBtn.textContent = "×";
          delBtn.title = "Delete custom prompt";
          delBtn.addEventListener("click", function () {
            apiFetch("/quick-prompts", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ action: "delete", id: item.id })
            }).then(function (res) {
              if (res.quick_prompts) renderQuickPrompts(res.quick_prompts);
              if (qpMsg) qpMsg.textContent = "Deleted '" + (item.title || "prompt") + "'.";
              setTimeout(function () { sendResize(); }, 40);
            }).catch(function (err) {
              if (qpMsg) qpMsg.textContent = "Delete failed: " + err.message;
            });
          });
          chip.appendChild(delBtn);
        }

        rowEl.appendChild(chip);
      });

      groupEl.appendChild(rowEl);
      qpList.appendChild(groupEl);
    });
  }

  document.querySelectorAll("[data-dtab]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      setDrawerTab(btn.getAttribute("data-dtab"));
    });
  });

  if (qpAddDetails) {
    qpAddDetails.addEventListener("toggle", function () {
      setTimeout(function () { sendResize(); }, 40);
    });
  }

  if (promptPreviewDetails) {
    promptPreviewDetails.addEventListener("toggle", function () {
      setTimeout(function () { sendResize(); }, 40);
    });
  }

  if (btnQpAdd) {
    btnQpAdd.addEventListener("click", function () {
      var title = qpNewTitle ? qpNewTitle.value.trim() : "";
      var body = qpNewBody ? qpNewBody.value.trim() : "";
      if (!title || !body) {
        if (qpMsg) qpMsg.textContent = "Enter both a short label and prompt text.";
        return;
      }
      if (qpMsg) qpMsg.textContent = "Saving...";
      apiFetch("/quick-prompts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: "add", title: title, prompt: body })
      }).then(function (res) {
        if (res.quick_prompts) renderQuickPrompts(res.quick_prompts);
        if (qpNewTitle) qpNewTitle.value = "";
        if (qpNewBody) qpNewBody.value = "";
        if (qpAddDetails) qpAddDetails.open = false;
        if (qpMsg) qpMsg.textContent = "";
        setStatus("Saved quick prompt: " + title);
        setTimeout(function () { sendResize(); }, 40);
      }).catch(function (err) {
        if (qpMsg) qpMsg.textContent = "Save failed: " + err.message;
      });
    });
  }

  if (btnPrompt && promptDrawer) {
    btnPrompt.addEventListener("click", function () {
      var opening = !promptDrawer.classList.contains("is-open");
      promptDrawer.classList.toggle("is-open", opening);
      btnPrompt.classList.toggle("is-active", opening);
      if (opening) {
        if (promptMsg) promptMsg.textContent = "";
        if (qpMsg) qpMsg.textContent = "";
        refreshStatus();
      } else {
        var active = getActiveTab();
        if (active) active.term.focus();
      }
      setTimeout(function () { sendResize(); }, 60);
    });
  }

  if (promptEditor) {
    promptEditor.addEventListener("input", function () {
      promptState.dirty = true;
      if (promptMsg) promptMsg.textContent = "Unsaved changes (applies to next launch)";
      updatePromptPreview();
    });
  }

  if (optContext) {
    optContext.addEventListener("change", updatePromptPreview);
  }

  if (btnPromptSave) {
    btnPromptSave.addEventListener("click", function () {
      savePrompt(false);
    });
  }

  if (btnPromptReset) {
    btnPromptReset.addEventListener("click", function () {
      savePrompt(true);
    });
  }

  if (btnPromptClose && promptDrawer) {
    btnPromptClose.addEventListener("click", closePromptDrawer);
  }

  document.querySelectorAll("[data-cli]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      startNewTab(btn.getAttribute("data-cli"));
    });
  });

  if (btnInterrupt) {
    btnInterrupt.addEventListener("click", function () {
      var active = getActiveTab();
      if (active) {
        sendJson(active, { type: "interrupt" });
        active.term.focus();
      }
    });
  }

  if (btnPaste) {
    btnPaste.addEventListener("click", function () {
      pasteFromClipboard();
    });
  }

  if (btnClear) {
    btnClear.addEventListener("click", function () {
      var active = getActiveTab();
      if (active && active.term) {
        active.term.clear();
        active.term.focus();
      }
    });
  }

  if (btnFontDec) {
    btnFontDec.addEventListener("click", function () {
      adjustFontSize(-1);
    });
  }

  if (btnFontInc) {
    btnFontInc.addEventListener("click", function () {
      adjustFontSize(1);
    });
  }

  if (btnRestart) {
    btnRestart.addEventListener("click", function () {
      restartActiveTab();
    });
  }

  function reattachSessionById(sessionId, takeover) {
    for (var i = 0; i < tabs.length; i++) {
      if (!tabs[i].closed && tabs[i].sessionId === sessionId) {
        activateTab(tabs[i].id);
        if (!tabs[i].ws || tabs[i].ws.readyState !== WebSocket.OPEN) {
          tabs[i].reattachDisabled = false;
          scheduleReconnect(tabs[i], 0);
        }
        return Promise.resolve(true);
      }
    }
    return apiFetch("/sessions/" + encodeURIComponent(sessionId)).then(function (info) {
      if (!takeover && info.attached) return false;
      for (var j = 0; j < tabs.length; j++) {
        if (!tabs[j].closed && tabs[j].sessionId === info.session_id) {
          activateTab(tabs[j].id);
          return true;
        }
      }
      var tab = createTab(info.cli || "shell");
      attachWebSocketToTab(tab, info.session_id, info.nonce, info.cli, info.cwd, { takeover: !!takeover });
      return true;
    });
  }

  if (btnDetached) {
    btnDetached.addEventListener("click", function (ev) {
      var list = detachedSessions.slice();
      if (list.length === 0) return;
      if (ev.shiftKey) {
        Promise.all(list.map(function (s) {
          return apiFetch("/sessions/" + encodeURIComponent(s.session_id) + "/stop", { method: "POST" }).catch(function () {});
        })).then(function () {
          setStatus("Stopped " + list.length + " detached session(s).");
          refreshStatus();
        });
        return;
      }
      Promise.all(list.map(function (s) {
        return reattachSessionById(s.session_id, false).catch(function () {});
      })).then(function () {
        setTimeout(function () { refreshStatus(); }, 250);
      });
    });
  }

  var lastWakeRefreshMs = 0;
  function maybeRefreshStatusOnWake() {
    var now = Date.now();
    if (now - lastWakeRefreshMs < 5000) return;
    lastWakeRefreshMs = now;
    refreshStatus();
  }

  function pingVisibleTabs() {
    if (document.hidden) return;
    for (var i = 0; i < tabs.length; i++) {
      var t = tabs[i];
      if (t.closed || t.exited || t.reattachDisabled || !t.sessionId) continue;
      if (t.ws && t.ws.readyState === WebSocket.OPEN) {
        if (!t.pongTimer) {
          (function (tabRef) {
            tabRef.pongTimer = setTimeout(function () {
              tabRef.pongTimer = null;
              closeTabSocketOnly(tabRef);
              scheduleReconnect(tabRef, 0);
            }, 5000);
          })(t);
          sendJson(t, { type: "ping" });
        }
      } else if (!t.ws) {
        scheduleReconnect(t, 0);
      }
    }
  }

  setInterval(pingVisibleTabs, 25000);
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden) {
      pingVisibleTabs();
      maybeRefreshStatusOnWake();
      setTimeout(function () { sendResize(); }, 60);
    }
  });
  window.addEventListener("focus", function () {
    pingVisibleTabs();
    maybeRefreshStatusOnWake();
    setTimeout(function () { sendResize(); }, 60);
  });

  function tryAutoReattachDetached() {
    if (isPopout || tabs.length > 0 || detachedSessions.length === 0) {
      return Promise.resolve(false);
    }
    var toAttach = detachedSessions.slice();
    return Promise.all(toAttach.map(function (s) {
      return reattachSessionById(s.session_id, false).catch(function () {});
    })).then(function () {
      refreshStatus();
      syncChrome();
      return true;
    });
  }

  refreshStatus().then(function () {
    var attachId = params.get("session");
    if (attachId) {
      reattachSessionById(attachId, true).catch(function (err) {
        setStatus("Could not reattach session (" + err.message + "). Pick a CLI above to start a new tab.");
      });
    } else if (!isPopout && detachedSessions.length > 0) {
      tryAutoReattachDetached();
    } else {
      syncChrome();
      // If Altium recreated the WebView2 HWND on dock/undock, the previous socket may still
      // be unwinding on the server for a few hundred ms; retry auto-reattach briefly.
      if (!isPopout) {
        [450, 1500].forEach(function (delayMs) {
          setTimeout(function () {
            if (tabs.length === 0) {
              refreshStatus().then(function () {
                if (tabs.length === 0 && detachedSessions.length > 0) {
                  tryAutoReattachDetached();
                }
              });
            }
          }, delayMs);
        });
      }
    }
  });
})();
""";
}
