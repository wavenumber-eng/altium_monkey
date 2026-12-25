using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net.WebSockets;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Channels;
using System.Threading.Tasks;
using AgentMonkey.Core.Http;

namespace AgentMonkey.Core.Terminal;

/// <summary>
/// Manages embedded Agent Terminal HTTP routes (<c>/terminal/&lt;token&gt;/...</c>),
/// RFC 6455 WebSocket upgrades (<c>/terminal/&lt;sessionId&gt;/ws</c>), and up to
/// <see cref="MaximumConcurrentSessions"/> live Windows ConPTY sessions.
/// </summary>
public sealed class TerminalSessionManager : IDisposable
{
    public const string RoutePrefix = "/terminal/";
    public const string SubProtocol = "am-pty";
    public const string NonceProtocolPrefix = "nonce.";
    public const string ControlNonceHeader = "X-Terminal-Nonce";
    public const int MaximumConcurrentSessions = 8;
    private const int OutputHistoryCapacity = 64 * 1024;
    private const int MaxClientMessageBytes = 512 * 1024;
    private const int MaxDrainOversizedMessageBytes = 4 * 1024 * 1024;
    private const int OutboundChannelCapacity = 256;
    private static readonly TimeSpan WebSocketSendTimeout = TimeSpan.FromSeconds(10);
    private static readonly TimeSpan ContextProbeTimeout = TimeSpan.FromMilliseconds(1500);
    private static readonly TimeSpan ThemeProbeTimeout = TimeSpan.FromMilliseconds(1000);
    private static readonly TimeSpan ContextCacheTtl = TimeSpan.FromSeconds(2);
    private static readonly TimeSpan DetachedExitedRetention = TimeSpan.FromSeconds(60);

    private static readonly Lazy<byte[]> XtermJs = new(() => LoadVendoredAsset("xterm.min.js"));
    private static readonly Lazy<byte[]> XtermCss = new(() => LoadVendoredAsset("xterm.css"));
    private static readonly Lazy<byte[]> FitAddonJs = new(() => LoadVendoredAsset("addon-fit.min.js"));

    private readonly Func<int> getPort;
    private readonly ServerIdentity identity;
    private readonly Func<CancellationToken, Task<TerminalContextSnapshot>>? contextProvider;
    private readonly Func<string>? themeProvider;
    private readonly Action<string?>? onPopOut;
    private readonly TerminalPromptStore promptStore;
    private readonly Func<TerminalProbeRequest, CancellationToken, Task<TerminalProbeResult>>? probeHandler;
    private readonly Action<string> log;
    private readonly string pageToken;
    private readonly string controlNonce;
    private readonly ConcurrentDictionary<string, TerminalSession> sessions = new(StringComparer.Ordinal);
    private readonly object sessionCreateGate = new();
    private readonly object contextCacheGate = new();
    private TerminalContextSnapshot? cachedContext;
    private DateTimeOffset cachedContextAtUtc;
    private int disposed;

    public TerminalSessionManager(
        Func<int> getPort,
        ServerIdentity identity,
        Action<string> log,
        Func<CancellationToken, Task<TerminalContextSnapshot>>? contextProvider = null,
        Action<string?>? onPopOut = null,
        TerminalPromptStore? promptStore = null,
        Func<TerminalProbeRequest, CancellationToken, Task<TerminalProbeResult>>? probeHandler = null,
        Func<string>? themeProvider = null)
    {
        this.getPort = getPort ?? throw new ArgumentNullException(nameof(getPort));
        this.identity = identity ?? throw new ArgumentNullException(nameof(identity));
        this.log = log ?? (_ => { });
        this.contextProvider = contextProvider;
        this.themeProvider = themeProvider;
        this.onPopOut = onPopOut;
        this.promptStore = promptStore ?? new TerminalPromptStore();
        this.probeHandler = probeHandler;
        pageToken = NewRandomHex(16);
        controlNonce = NewRandomHex(16);
    }

    public string PageToken => pageToken;

    internal string ControlNonce => controlNonce;

    public int ActiveSessionCount => sessions.Count;

    public static bool IsTerminalPath(string path) =>
        path.StartsWith(RoutePrefix, StringComparison.Ordinal);

    /// <summary>Builds the loopback <c>127.0.0.1</c> URL for the Agent Terminal page.</summary>
    public string BuildPageUrl(string? sessionId = null, bool popout = false)
    {
        int port = getPort();
        var sb = new StringBuilder();
        sb.Append("http://127.0.0.1:").Append(port.ToString(CultureInfo.InvariantCulture));
        sb.Append(RoutePrefix).Append(pageToken).Append("/index.html");
        bool hasQuery = false;
        if (!string.IsNullOrWhiteSpace(sessionId))
        {
            sb.Append("?session=").Append(Uri.EscapeDataString(sessionId.Trim()));
            hasQuery = true;
        }

        if (popout)
        {
            sb.Append(hasQuery ? "&popout=1" : "?popout=1");
        }

        return sb.ToString();
    }

    /// <summary>
    /// Creates a live ConPTY session for an explicit command line (primarily used by host-free tests).
    /// </summary>
    internal (string SessionId, string Nonce) CreateDirectSessionForTest(
        string commandLine,
        string workingDirectory,
        short cols = 80,
        short rows = 24)
    {
        lock (sessionCreateGate)
        {
            ThrowIfDisposed();
            PruneExitedDeadSessionsIfAtCapacity();
            if (sessions.Count >= MaximumConcurrentSessions)
            {
                throw new InvalidOperationException("Maximum concurrent terminal sessions reached.");
            }

            string sessionId = NewRandomHex(12);
            string nonce = NewRandomHex(16);
            ConPtyProcess pty = ConPtyProcess.Start(commandLine, workingDirectory, cols, rows, BuildChildEnvironment());
            var session = new TerminalSession(sessionId, nonce, "test", workingDirectory, pty, log);
            sessions[sessionId] = session;
            session.StartPump();
            return (sessionId, nonce);
        }
    }

    /// <summary>Handles HTTP requests under <c>/terminal/...</c>.</summary>
    public async Task<HttpResponse> HandleHttpAsync(
        HttpRequest request,
        Func<int, string, string, HttpResponse> error,
        CancellationToken cancellation)
    {
        HttpResponse response = await HandleHttpCoreAsync(request, error, cancellation).ConfigureAwait(false);
        ApplySecurityHeaders(response, getPort());
        return response;
    }

    /// <summary>
    /// Handles RFC 6455 WebSocket upgrade requests on <c>/terminal/&lt;sessionId&gt;/ws</c>
    /// with mandatory CSWSH protections: exact loopback Host, mandatory exact
    /// <c>Origin: http://127.0.0.1:&lt;port&gt;</c>, ephemeral 128-bit nonce in
    /// <c>Sec-WebSocket-Protocol</c> (<c>am-pty, nonce.&lt;hex&gt;</c>), negotiating back
    /// ONLY <c>am-pty</c>, and single-client exclusive attachment per PTY session.
    /// </summary>
    public Task<WebSocketUpgradeDecision?> TryUpgradeWebSocketAsync(
        HttpRequest request,
        Func<int, string, string, HttpResponse> error,
        CancellationToken cancellation)
    {
        if (!TryExtractWebSocketSessionId(request.Path, out string sessionId))
        {
            return Task.FromResult<WebSocketUpgradeDecision?>(null);
        }

        int port = getPort();
        string portText = port.ToString(CultureInfo.InvariantCulture);

        // 1. Exact Host check (127.0.0.1:<port> or localhost:<port>)
        string? host = request.Header("Host");
        bool hostOk = host is not null &&
            (string.Equals(host, "127.0.0.1:" + portText, StringComparison.Ordinal) ||
             string.Equals(host, "localhost:" + portText, StringComparison.OrdinalIgnoreCase));
        if (!hostOk)
        {
            return Task.FromResult<WebSocketUpgradeDecision?>(
                WebSocketUpgradeDecision.Reject(error(403, "bad_host", "WebSocket Host header must name 127.0.0.1 or localhost on port " + portText + ".")));
        }

        // 2. Mandatory exact Origin check (CSWSH mitigation: reject missing or mismatched Origin with 403)
        string expectedOrigin = "http://127.0.0.1:" + portText;
        string? origin = request.Header("Origin");
        if (string.IsNullOrEmpty(origin) || !string.Equals(origin, expectedOrigin, StringComparison.Ordinal))
        {
            return Task.FromResult<WebSocketUpgradeDecision?>(
                WebSocketUpgradeDecision.Reject(error(403, "bad_origin", "WebSocket upgrade requires exact Origin: " + expectedOrigin + ".")));
        }

        // 3. Validate RFC 6455 upgrade headers before touching session state
        string? version = request.Header("Sec-WebSocket-Version")?.Trim();
        string? key = request.Header("Sec-WebSocket-Key")?.Trim();
        if (!string.Equals(version, "13", StringComparison.Ordinal) || !WebSocketHandshake.IsValidKey(key))
        {
            return Task.FromResult<WebSocketUpgradeDecision?>(
                WebSocketUpgradeDecision.Reject(error(400, "invalid_websocket_upgrade", "WebSocket upgrade requires Sec-WebSocket-Version: 13 and a valid Sec-WebSocket-Key.")));
        }

        // 4. Authenticate via Sec-WebSocket-Protocol: am-pty, nonce.<hex>
        IReadOnlyList<string> protocols = WebSocketHandshake.ParseSubProtocols(request.Header("Sec-WebSocket-Protocol"));
        bool hasSubProtocol = false;
        string? suppliedNonce = null;
        foreach (string proto in protocols)
        {
            if (string.Equals(proto, SubProtocol, StringComparison.Ordinal))
            {
                hasSubProtocol = true;
            }
            else if (proto.StartsWith(NonceProtocolPrefix, StringComparison.Ordinal))
            {
                suppliedNonce = proto.Substring(NonceProtocolPrefix.Length);
            }
        }

        if (!hasSubProtocol || string.IsNullOrWhiteSpace(suppliedNonce))
        {
            return Task.FromResult<WebSocketUpgradeDecision?>(
                WebSocketUpgradeDecision.Reject(error(403, "invalid_subprotocol", "WebSocket upgrade requires Sec-WebSocket-Protocol: am-pty, nonce.<hex>.")));
        }

        // 5. Lookup session and verify ephemeral 128-bit session nonce in constant time
        if (!sessions.TryGetValue(sessionId, out TerminalSession? session))
        {
            return Task.FromResult<WebSocketUpgradeDecision?>(
                WebSocketUpgradeDecision.Reject(error(404, "session_not_found", "No terminal session exists for '" + sessionId + "'.")));
        }

        if (!FixedTimeEquals(suppliedNonce, session.Nonce))
        {
            return Task.FromResult<WebSocketUpgradeDecision?>(
                WebSocketUpgradeDecision.Reject(error(403, "invalid_session_nonce", "Invalid terminal session nonce.")));
        }

        // 6. Enforce single-client exclusive attachment per PTY session unless explicit ?takeover=1 handoff is requested
        bool takeover = TryParseQueryFlag(request.Query, "takeover");
        long? sinceOffset = TryParseQueryInt64(request.Query, "since");
        if (!session.TryAcquireClient(takeover, out long attachmentId))
        {
            return Task.FromResult<WebSocketUpgradeDecision?>(
                WebSocketUpgradeDecision.Reject(error(409, "session_already_attached", "Another client is already attached to this terminal session.")));
        }

        // Negotiate back ONLY "am-pty" (never echo back nonce.<hex>).
        return Task.FromResult<WebSocketUpgradeDecision?>(
            WebSocketUpgradeDecision.Accept(
                SubProtocol,
                (socket, ct) => session.RunWebSocketAsync(socket, attachmentId, sinceOffset, ct),
                () => session.ReleaseUnstartedAttachment(attachmentId)));
    }

    public void StopSession(string sessionId)
    {
        if (string.IsNullOrWhiteSpace(sessionId))
        {
            return;
        }

        if (sessions.TryRemove(sessionId, out TerminalSession? removed))
        {
            removed.Dispose();
        }
    }

    public void Dispose()
    {
        if (Interlocked.Exchange(ref disposed, 1) != 0)
        {
            return;
        }

        foreach (KeyValuePair<string, TerminalSession> kv in sessions.ToArray())
        {
            if (sessions.TryRemove(kv.Key, out TerminalSession? session))
            {
                try
                {
                    session.Dispose();
                }
                catch
                {
                }
            }
        }
    }

    private async Task<HttpResponse> HandleHttpCoreAsync(
        HttpRequest request,
        Func<int, string, string, HttpResponse> error,
        CancellationToken cancellation)
    {
        string pathOnly = StripQuery(request.Path);
        string rest = pathOnly.Substring(RoutePrefix.Length);
        int slash = rest.IndexOf('/');
        string token = slash < 0 ? rest : rest.Substring(0, slash);
        string relative = slash < 0 ? string.Empty : rest.Substring(slash + 1);

        if (token.Length == 0 || !FixedTimeEquals(token, pageToken))
        {
            return error(404, "terminal_not_found", "Unknown terminal route.");
        }

        // Static page & vendored xterm.js assets
        if (relative.Length == 0 || string.Equals(relative, "index.html", StringComparison.OrdinalIgnoreCase))
        {
            if (!IsGetOrHead(request.Method))
            {
                return MethodNotAllowed(request.Path, "GET, HEAD", error);
            }

            string theme = await ResolveThemeAsync(cancellation).ConfigureAwait(false);
            byte[] html = TerminalHtmlRenderer.RenderIndexHtml(pageToken, controlNonce, getPort(), theme);
            return string.Equals(request.Method, "HEAD", StringComparison.Ordinal)
                ? new HttpResponse(200, Array.Empty<byte>(), "text/html; charset=utf-8")
                : new HttpResponse(200, html, "text/html; charset=utf-8");
        }

        if (relative.StartsWith("assets/", StringComparison.Ordinal))
        {
            if (!IsGetOrHead(request.Method))
            {
                return MethodNotAllowed(request.Path, "GET, HEAD", error);
            }

            return ServeVendoredAsset(request.Method, relative.Substring("assets/".Length), error);
        }

        // Authenticated control endpoints below require X-Terminal-Nonce
        string? suppliedNonce = request.Header(ControlNonceHeader);
        if (string.IsNullOrEmpty(suppliedNonce) || !FixedTimeEquals(suppliedNonce, controlNonce))
        {
            return error(403, "invalid_terminal_nonce", "Missing or invalid " + ControlNonceHeader + " header.");
        }

        if (string.Equals(relative, "status", StringComparison.Ordinal))
        {
            if (!string.Equals(request.Method, "GET", StringComparison.Ordinal))
            {
                return MethodNotAllowed(request.Path, "GET", error);
            }

            return await HandleStatusAsync(cancellation).ConfigureAwait(false);
        }

        if (string.Equals(relative, "prompt", StringComparison.Ordinal))
        {
            if (!string.Equals(request.Method, "POST", StringComparison.Ordinal))
            {
                return MethodNotAllowed(request.Path, "POST", error);
            }

            HttpResponse? badOrigin = RequireExactOrigin(request, error);
            if (badOrigin is not null)
            {
                return badOrigin;
            }

            return await HandleUpdatePromptAsync(request, error, cancellation).ConfigureAwait(false);
        }

        if (string.Equals(relative, "quick-prompts", StringComparison.Ordinal))
        {
            if (!string.Equals(request.Method, "POST", StringComparison.Ordinal))
            {
                return MethodNotAllowed(request.Path, "POST", error);
            }

            HttpResponse? badOrigin = RequireExactOrigin(request, error);
            if (badOrigin is not null)
            {
                return badOrigin;
            }

            return HandleQuickPrompts(request, error);
        }

        if (string.Equals(relative, "probe", StringComparison.Ordinal))
        {
            if (!string.Equals(request.Method, "POST", StringComparison.Ordinal))
            {
                return MethodNotAllowed(request.Path, "POST", error);
            }

            HttpResponse? badOrigin = RequireExactOrigin(request, error);
            if (badOrigin is not null)
            {
                return badOrigin;
            }

            return await HandleProbeAsync(request, error, cancellation).ConfigureAwait(false);
        }

        if (string.Equals(relative, "sessions", StringComparison.Ordinal))
        {
            if (!string.Equals(request.Method, "POST", StringComparison.Ordinal))
            {
                return MethodNotAllowed(request.Path, "POST", error);
            }

            HttpResponse? badOrigin = RequireExactOrigin(request, error);
            if (badOrigin is not null)
            {
                return badOrigin;
            }

            return await HandleCreateSessionAsync(request, error, cancellation).ConfigureAwait(false);
        }

        if (string.Equals(relative, "popout", StringComparison.Ordinal))
        {
            if (!string.Equals(request.Method, "POST", StringComparison.Ordinal))
            {
                return MethodNotAllowed(request.Path, "POST", error);
            }

            HttpResponse? badOrigin = RequireExactOrigin(request, error);
            if (badOrigin is not null)
            {
                return badOrigin;
            }

            string? sessionId = null;
            if (request.Body.Length > 0)
            {
                try
                {
                    using JsonDocument doc = JsonDocument.Parse(request.Body);
                    if (doc.RootElement.ValueKind == JsonValueKind.Object &&
                        doc.RootElement.TryGetProperty("session_id", out JsonElement sEl) &&
                        sEl.ValueKind == JsonValueKind.String)
                    {
                        sessionId = sEl.GetString()?.Trim();
                    }
                }
                catch (JsonException)
                {
                }
            }

            if (!string.IsNullOrWhiteSpace(sessionId) &&
                sessions.TryGetValue(sessionId!, out TerminalSession? popSession))
            {
                popSession.DetachClient();
            }

            try
            {
                onPopOut?.Invoke(sessionId);
            }
            catch (Exception ex)
            {
                log("terminal popout callback failed: " + ex.Message);
                return error(500, "popout_failed", "Could not open Pop Out terminal window: " + ex.Message);
            }

            return new HttpResponse(200, JsonSerializer.SerializeToUtf8Bytes(new { ok = true }));
        }

        if (relative.StartsWith("sessions/", StringComparison.Ordinal))
        {
            string sub = relative.Substring("sessions/".Length);
            int subSlash = sub.IndexOf('/');
            string sessionId = subSlash < 0 ? sub : sub.Substring(0, subSlash);
            string action = subSlash < 0 ? string.Empty : sub.Substring(subSlash + 1);

            if (action.Length == 0)
            {
                if (!string.Equals(request.Method, "GET", StringComparison.Ordinal))
                {
                    return MethodNotAllowed(request.Path, "GET", error);
                }

                if (!sessions.TryGetValue(sessionId, out TerminalSession? found))
                {
                    return error(404, "session_not_found", "No active terminal session exists for '" + sessionId + "'.");
                }

                byte[] infoBytes = JsonSerializer.SerializeToUtf8Bytes(new
                {
                    session_id = found.SessionId,
                    nonce = found.Nonce,
                    cli = found.CliId,
                    cwd = found.WorkingDirectory,
                    ws_path = RoutePrefix + found.SessionId + "/ws",
                    attached = found.HasAttachedClient,
                    attachment_id = found.ActiveAttachmentId,
                    exited = found.HasExited,
                    exit_code = found.ExitCode,
                    output_bytes = found.TotalOutputBytes,
                });
                return new HttpResponse(200, infoBytes);
            }

            if (string.Equals(action, "detach", StringComparison.Ordinal))
            {
                if (!string.Equals(request.Method, "POST", StringComparison.Ordinal))
                {
                    return MethodNotAllowed(request.Path, "POST", error);
                }

                HttpResponse? badOrigin = RequireExactOrigin(request, error);
                if (badOrigin is not null)
                {
                    return badOrigin;
                }

                if (sessions.TryGetValue(sessionId, out TerminalSession? detachTarget))
                {
                    detachTarget.DetachClient();
                }

                return new HttpResponse(200, JsonSerializer.SerializeToUtf8Bytes(new { ok = true }));
            }

            if (string.Equals(action, "stop", StringComparison.Ordinal))
            {
                if (!string.Equals(request.Method, "POST", StringComparison.Ordinal))
                {
                    return MethodNotAllowed(request.Path, "POST", error);
                }

                HttpResponse? badOrigin = RequireExactOrigin(request, error);
                if (badOrigin is not null)
                {
                    return badOrigin;
                }

                StopSession(sessionId);
                return new HttpResponse(200, JsonSerializer.SerializeToUtf8Bytes(new { ok = true }));
            }
        }

        return error(404, "not_found", "No Agent Terminal route exists for " + pathOnly + ".");
    }

    private async Task<HttpResponse> HandleStatusAsync(CancellationToken cancellation)
    {
        PruneStaleExitedSessions();
        TerminalSettingsData statusSettings = promptStore.LoadSettings();
        IReadOnlyList<TerminalCliInfo> clis = TerminalCliCatalog.DiscoverInstalledClis(extraPathDirs: statusSettings.ExtraPathDirs);
        TerminalContextSnapshot ctx = await BuildContextSnapshotAsync(cancellation, includeEndpoints: true).ConfigureAwait(false);
        string? projectName = string.IsNullOrWhiteSpace(ctx.ProjectPath) ? null : Path.GetFileName(ctx.ProjectPath);
        string? customPrompt = promptStore.LoadCustomSystemPrompt();
        object promptInfo = BuildPromptPayload(ctx, customPrompt);
        IReadOnlyList<QuickPromptItem> quickPrompts = promptStore.GetAllQuickPrompts();
        IReadOnlyList<string> openProjects = ctx.OpenProjects ?? Array.Empty<string>();
        var sessionSummaries = sessions.Values
            .OrderBy(s => s.CreatedAtUtc)
            .Select(s => new
            {
                session_id = s.SessionId,
                cli = s.CliId,
                cwd = s.WorkingDirectory,
                attached = s.HasAttachedClient,
                exited = s.HasExited,
                exit_code = s.ExitCode,
                created_at_utc = s.CreatedAtUtc.ToString("O", CultureInfo.InvariantCulture),
                detached_at_utc = s.DetachedAtUtc?.ToString("O", CultureInfo.InvariantCulture),
            })
            .ToArray();

        byte[] body = JsonSerializer.SerializeToUtf8Bytes(new
        {
            theme = ctx.Theme,
            active_sessions = sessionSummaries.Length,
            max_sessions = MaximumConcurrentSessions,
            sessions = sessionSummaries,
            clis = clis.Select(c => new
            {
                id = c.Id,
                label = c.Label,
                installed = c.Installed,
                executable_path = c.ExecutablePath,
                install_hint = c.InstallHint,
            }),
            context = new
            {
                host_version = ctx.HostVersion,
                project_path = ctx.ProjectPath,
                project_name = projectName,
                open_projects = openProjects.Select(p => new
                {
                    name = Path.GetFileName(p),
                    path = p,
                    focused = !string.IsNullOrWhiteSpace(ctx.ProjectPath) &&
                        string.Equals(p, ctx.ProjectPath, StringComparison.OrdinalIgnoreCase),
                }),
                document_path = ctx.DocumentPath,
                document_kind = ctx.DocumentKind,
                selection_count = ctx.SelectionCount,
                working_directory = TerminalCliCatalog.ResolveWorkingDirectory(ctx.ProjectPath),
                endpoints = ctx.Endpoints.Select(e => new { name = e.Name, url = e.Url }),
            },
            prompt = promptInfo,
            quick_prompts = SerializeQuickPrompts(quickPrompts),
        });

        return new HttpResponse(200, body);
    }

    private HttpResponse HandleQuickPrompts(HttpRequest request, Func<int, string, string, HttpResponse> error)
    {
        string action = string.Empty;
        string? id = null;
        string? title = null;
        string? promptText = null;

        try
        {
            using JsonDocument doc = JsonDocument.Parse(request.Body.Length == 0 ? "{}"u8.ToArray() : request.Body);
            JsonElement root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
            {
                return error(400, "invalid_input", "Quick prompts payload must be a JSON object.");
            }

            if (root.TryGetProperty("action", out JsonElement actEl) && actEl.ValueKind == JsonValueKind.String)
            {
                action = (actEl.GetString() ?? string.Empty).Trim().ToLowerInvariant();
            }

            if (root.TryGetProperty("id", out JsonElement idEl) && idEl.ValueKind == JsonValueKind.String)
            {
                id = idEl.GetString()?.Trim();
            }

            if (root.TryGetProperty("title", out JsonElement titleEl) && titleEl.ValueKind == JsonValueKind.String)
            {
                title = titleEl.GetString()?.Trim();
            }

            if (root.TryGetProperty("prompt", out JsonElement pEl) && pEl.ValueKind == JsonValueKind.String)
            {
                promptText = pEl.GetString()?.Trim();
            }
        }
        catch (JsonException ex)
        {
            return error(400, "invalid_json", "Invalid quick prompt JSON: " + ex.Message);
        }

        try
        {
            if (action == "add")
            {
                QuickPromptItem added = promptStore.AddQuickPrompt(title ?? string.Empty, promptText ?? string.Empty);
                byte[] body = JsonSerializer.SerializeToUtf8Bytes(new
                {
                    ok = true,
                    added_id = added.Id,
                    quick_prompts = SerializeQuickPrompts(promptStore.GetAllQuickPrompts()),
                });
                return new HttpResponse(200, body);
            }

            if (action == "delete")
            {
                if (string.IsNullOrWhiteSpace(id))
                {
                    return error(400, "invalid_input", "id is required to delete a quick prompt.");
                }

                promptStore.DeleteQuickPrompt(id!);
                byte[] body = JsonSerializer.SerializeToUtf8Bytes(new
                {
                    ok = true,
                    quick_prompts = SerializeQuickPrompts(promptStore.GetAllQuickPrompts()),
                });
                return new HttpResponse(200, body);
            }

            return error(400, "invalid_input", "action must be 'add' or 'delete'.");
        }
        catch (ArgumentException ex)
        {
            return error(400, "invalid_input", ex.Message);
        }
        catch (InvalidOperationException ex)
        {
            return error(400, "limit_reached", ex.Message);
        }
        catch (Exception ex)
        {
            log("could not update quick prompts: " + ex.Message);
            return error(500, "quick_prompt_save_failed", "Could not save quick prompt: " + ex.Message);
        }
    }

    private static object[] SerializeQuickPrompts(IReadOnlyList<QuickPromptItem> items) =>
        items.Select(q => (object)new
        {
            id = q.Id,
            title = q.Title,
            prompt = q.Prompt,
            is_built_in = q.IsBuiltIn,
            category = string.IsNullOrWhiteSpace(q.Category)
                ? (q.IsBuiltIn ? "General" : "Custom")
                : q.Category,
        }).ToArray();

    private async Task<HttpResponse> HandleUpdatePromptAsync(
        HttpRequest request,
        Func<int, string, string, HttpResponse> error,
        CancellationToken cancellation)
    {
        string? requestedPrompt = null;
        bool reset = false;

        try
        {
            using JsonDocument doc = JsonDocument.Parse(request.Body.Length == 0 ? "{}"u8.ToArray() : request.Body);
            JsonElement root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
            {
                return error(400, "invalid_input", "Prompt payload must be a JSON object.");
            }

            if (root.TryGetProperty("reset", out JsonElement resetEl) &&
                resetEl.ValueKind == JsonValueKind.True)
            {
                reset = true;
            }
            else if (root.TryGetProperty("system_prompt", out JsonElement promptEl))
            {
                if (promptEl.ValueKind == JsonValueKind.String)
                {
                    requestedPrompt = promptEl.GetString();
                }
                else if (promptEl.ValueKind != JsonValueKind.Null)
                {
                    return error(400, "invalid_input", "system_prompt must be a string or null.");
                }
            }
        }
        catch (JsonException ex)
        {
            return error(400, "invalid_json", "Invalid prompt JSON: " + ex.Message);
        }

        string? saved;
        try
        {
            saved = promptStore.SaveCustomSystemPrompt(reset ? null : requestedPrompt);
        }
        catch (Exception ex)
        {
            log("could not save terminal prompt settings: " + ex.Message);
            return error(500, "prompt_save_failed", "Could not save prompt settings: " + ex.Message);
        }

        TerminalContextSnapshot ctx = await BuildContextSnapshotAsync(cancellation).ConfigureAwait(false);
        byte[] body = JsonSerializer.SerializeToUtf8Bytes(new
        {
            ok = true,
            prompt = BuildPromptPayload(ctx, saved),
        });
        return new HttpResponse(200, body);
    }

    private async Task<HttpResponse> HandleProbeAsync(
        HttpRequest request,
        Func<int, string, string, HttpResponse> error,
        CancellationToken cancellation)
    {
        if (probeHandler is null)
        {
            return error(503, "probe_unavailable", "Altium cross-probing is not connected in this host.");
        }

        string? designator = null;
        List<string>? designators = null;
        string? pin = null;
        string? targetKind = null;
        string? net = null;
        string? documentPath = null;
        string? projectPath = null;
        string? reportUrl = null;
        string? libraryPath = null;
        string? libraryItem = null;
        bool? libraryIsSymbol = null;
        List<string>? objectIds = null;

        try
        {
            using JsonDocument doc = JsonDocument.Parse(request.Body.Length == 0 ? "{}"u8.ToArray() : request.Body);
            JsonElement root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
            {
                return error(400, "invalid_input", "Probe payload must be a JSON object.");
            }

            if (root.TryGetProperty("designator", out JsonElement desEl) && desEl.ValueKind == JsonValueKind.String)
            {
                designator = desEl.GetString()?.Trim();
            }

            if (root.TryGetProperty("designators", out JsonElement desListEl) && desListEl.ValueKind == JsonValueKind.Array)
            {
                designators = new List<string>();
                foreach (JsonElement item in desListEl.EnumerateArray())
                {
                    if (item.ValueKind == JsonValueKind.String)
                    {
                        string? d = item.GetString()?.Trim();
                        if (!string.IsNullOrEmpty(d))
                        {
                            designators.Add(d);
                        }
                    }
                }
            }

            if (root.TryGetProperty("pin", out JsonElement pinEl) && pinEl.ValueKind == JsonValueKind.String)
            {
                pin = pinEl.GetString()?.Trim();
            }

            if (root.TryGetProperty("target_kind", out JsonElement kindEl) && kindEl.ValueKind == JsonValueKind.String)
            {
                string? k = kindEl.GetString()?.Trim().ToLowerInvariant();
                if (k is "sch" or "pcb")
                {
                    targetKind = k;
                }
            }

            if (root.TryGetProperty("net", out JsonElement netEl) && netEl.ValueKind == JsonValueKind.String)
            {
                net = netEl.GetString()?.Trim();
            }

            if (root.TryGetProperty("document_path", out JsonElement docEl) && docEl.ValueKind == JsonValueKind.String)
            {
                documentPath = docEl.GetString()?.Trim();
            }

            if (root.TryGetProperty("project_path", out JsonElement projEl) && projEl.ValueKind == JsonValueKind.String)
            {
                projectPath = projEl.GetString()?.Trim();
            }

            if (root.TryGetProperty("report_url", out JsonElement repEl) && repEl.ValueKind == JsonValueKind.String)
            {
                reportUrl = repEl.GetString()?.Trim();
            }

            if (root.TryGetProperty("library_path", out JsonElement libPathEl) && libPathEl.ValueKind == JsonValueKind.String)
            {
                libraryPath = libPathEl.GetString()?.Trim();
            }

            if (root.TryGetProperty("library_item", out JsonElement libItemEl) && libItemEl.ValueKind == JsonValueKind.String)
            {
                libraryItem = libItemEl.GetString()?.Trim();
            }

            if (root.TryGetProperty("library_is_symbol", out JsonElement libSymEl) &&
                (libSymEl.ValueKind == JsonValueKind.True || libSymEl.ValueKind == JsonValueKind.False))
            {
                libraryIsSymbol = libSymEl.GetBoolean();
            }

            if (root.TryGetProperty("object_ids", out JsonElement idsEl) && idsEl.ValueKind == JsonValueKind.Array)
            {
                objectIds = new List<string>();
                foreach (JsonElement item in idsEl.EnumerateArray())
                {
                    if (item.ValueKind == JsonValueKind.String)
                    {
                        string? id = item.GetString()?.Trim();
                        if (!string.IsNullOrEmpty(id))
                        {
                            objectIds.Add(id);
                        }
                    }
                }
            }
        }
        catch (JsonException ex)
        {
            return error(400, "invalid_json", "Invalid probe JSON: " + ex.Message);
        }

        if (string.IsNullOrWhiteSpace(designator) &&
            (designators is null || designators.Count == 0) &&
            string.IsNullOrWhiteSpace(net) &&
            string.IsNullOrWhiteSpace(documentPath) &&
            string.IsNullOrWhiteSpace(projectPath) &&
            string.IsNullOrWhiteSpace(reportUrl) &&
            string.IsNullOrWhiteSpace(libraryItem))
        {
            return error(400, "invalid_input", "Provide designator, designators, net, document_path, project_path, report_url, or library_item to cross-probe.");
        }

        try
        {
            TerminalProbeResult result = await probeHandler(
                new TerminalProbeRequest(
                    designator,
                    net,
                    documentPath,
                    objectIds,
                    designators,
                    pin,
                    targetKind,
                    projectPath,
                    reportUrl,
                    libraryPath,
                    libraryItem,
                    libraryIsSymbol),
                cancellation).ConfigureAwait(false);
            byte[] payload = JsonSerializer.SerializeToUtf8Bytes(new
            {
                ok = result.Ok,
                summary = result.Summary,
                document_path = result.DocumentPath,
            });
            return new HttpResponse(200, payload);
        }
        catch (Exception ex)
        {
            log("terminal cross-probe failed: " + ex.Message);
            return error(500, "probe_failed", "Cross-probe failed: " + ex.Message);
        }
    }

    private object BuildPromptPayload(TerminalContextSnapshot ctx, string? customPrompt)
    {
        string effective = string.IsNullOrWhiteSpace(customPrompt)
            ? TerminalCliCatalog.DefaultSystemPrompt
            : customPrompt!;
        string liveContext = TerminalCliCatalog.BuildLiveWorkspaceContext(ctx);
        string fullPreview = TerminalCliCatalog.BuildOrientationPrompt(ctx, customPrompt);
        return new
        {
            default_system_prompt = TerminalCliCatalog.DefaultSystemPrompt,
            custom_system_prompt = customPrompt,
            effective_system_prompt = effective,
            is_custom = !string.IsNullOrWhiteSpace(customPrompt),
            live_context_preview = liveContext,
            full_prompt_preview = fullPreview,
            settings_path = promptStore.SettingsPath,
        };
    }

    private async Task<HttpResponse> HandleCreateSessionAsync(
        HttpRequest request,
        Func<int, string, string, HttpResponse> error,
        CancellationToken cancellation)
    {
        string cliId = "shell";
        bool autoContext = true;
        bool yolo = true;
        short cols = 120;
        short rows = 32;
        string? replaceSessionId = null;
        bool hasExplicitSystemPrompt = false;
        string? explicitSystemPrompt = null;

        try
        {
            using JsonDocument doc = JsonDocument.Parse(request.Body.Length == 0 ? "{}"u8.ToArray() : request.Body);
            JsonElement root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
            {
                return error(400, "invalid_input", "Terminal session payload must be a JSON object.");
            }

            if (root.TryGetProperty("cli", out JsonElement cliEl) && cliEl.ValueKind == JsonValueKind.String)
            {
                cliId = (cliEl.GetString() ?? "shell").Trim().ToLowerInvariant();
            }

            if (root.TryGetProperty("auto_context", out JsonElement ctxEl) &&
                (ctxEl.ValueKind == JsonValueKind.True || ctxEl.ValueKind == JsonValueKind.False))
            {
                autoContext = ctxEl.GetBoolean();
            }

            if (root.TryGetProperty("yolo", out JsonElement yoloEl) &&
                (yoloEl.ValueKind == JsonValueKind.True || yoloEl.ValueKind == JsonValueKind.False))
            {
                yolo = yoloEl.GetBoolean();
            }

            if (root.TryGetProperty("cols", out JsonElement colsEl) && colsEl.ValueKind == JsonValueKind.Number && colsEl.TryGetInt32(out int c))
            {
                cols = (short)Math.Clamp(c, 2, 500);
            }

            if (root.TryGetProperty("rows", out JsonElement rowsEl) && rowsEl.ValueKind == JsonValueKind.Number && rowsEl.TryGetInt32(out int r))
            {
                rows = (short)Math.Clamp(r, 1, 200);
            }

            if (root.TryGetProperty("replace_session_id", out JsonElement repEl) && repEl.ValueKind == JsonValueKind.String)
            {
                replaceSessionId = repEl.GetString()?.Trim();
            }

            if (root.TryGetProperty("system_prompt", out JsonElement promptEl) && promptEl.ValueKind == JsonValueKind.String)
            {
                hasExplicitSystemPrompt = true;
                explicitSystemPrompt = TerminalPromptStore.NormalizeOverride(promptEl.GetString());
            }
        }
        catch (JsonException ex)
        {
            return error(400, "invalid_json", "Invalid terminal launch JSON: " + ex.Message);
        }

        if (!string.IsNullOrWhiteSpace(replaceSessionId))
        {
            StopSession(replaceSessionId!);
        }

        TerminalSettingsData launchSettings = promptStore.LoadSettings();
        IReadOnlyList<TerminalCliInfo> clis = TerminalCliCatalog.DiscoverInstalledClis(extraPathDirs: launchSettings.ExtraPathDirs);
        TerminalCliInfo? selected = clis.FirstOrDefault(c => string.Equals(c.Id, cliId, StringComparison.Ordinal));
        if (selected is null)
        {
            return error(400, "unsupported_cli", "Unsupported CLI '" + cliId + "'. Expected agy, claude, codex, or shell.");
        }

        if (!selected.Installed || string.IsNullOrWhiteSpace(selected.ExecutablePath))
        {
            return error(404, "cli_not_installed", selected.Label + " is not installed. " + selected.InstallHint);
        }

        bool needsEndpoints = autoContext && !string.Equals(selected.Id, "shell", StringComparison.Ordinal);
        TerminalContextSnapshot ctx = await BuildContextSnapshotAsync(cancellation, includeEndpoints: needsEndpoints).ConfigureAwait(false);
        string cwd = TerminalCliCatalog.ResolveWorkingDirectory(ctx.ProjectPath);
        string? customSystemPrompt = hasExplicitSystemPrompt
            ? explicitSystemPrompt
            : promptStore.LoadCustomSystemPrompt();
        TerminalLaunchCommand launch = TerminalCliCatalog.BuildLaunchCommand(
            selected.Id,
            selected.ExecutablePath!,
            cwd,
            autoContext,
            yolo,
            ctx,
            customSystemPrompt);

        TerminalSession created;
        lock (sessionCreateGate)
        {
            if (Volatile.Read(ref disposed) != 0)
            {
                return error(503, "server_stopping", "Agent Monkey server is shutting down.");
            }

            PruneExitedDeadSessionsIfAtCapacity();
            if (sessions.Count >= MaximumConcurrentSessions)
            {
                return error(429, "too_many_terminal_sessions",
                    "Maximum concurrent Agent Terminal sessions (" + MaximumConcurrentSessions.ToString(CultureInfo.InvariantCulture) + ") reached. Close or restart an existing terminal first.");
            }

            string sessionId = NewRandomHex(12);
            string nonce = NewRandomHex(16);
            Dictionary<string, string> env = BuildChildEnvironment();

            ConPtyProcess pty;
            try
            {
                pty = ConPtyProcess.Start(launch.CommandLine, launch.WorkingDirectory, cols, rows, env);
            }
            catch (Exception ex)
            {
                log("terminal launch failed for " + launch.CliId + ": " + ex.Message);
                return error(500, "terminal_launch_failed", "Could not start " + selected.Label + ": " + ex.Message);
            }

            created = new TerminalSession(sessionId, nonce, launch.CliId, launch.WorkingDirectory, pty, log);
            sessions[sessionId] = created;
            created.StartPump();
        }

        log("terminal session " + created.SessionId + " started: " + launch.DisplaySummary + " in " + launch.WorkingDirectory);

        byte[] payload = JsonSerializer.SerializeToUtf8Bytes(new
        {
            session_id = created.SessionId,
            nonce = created.Nonce,
            ws_path = RoutePrefix + created.SessionId + "/ws",
            cli = created.CliId,
            cwd = created.WorkingDirectory,
            command_preview = launch.DisplaySummary,
        });
        return new HttpResponse(200, payload);
    }

    internal Dictionary<string, string> BuildChildEnvironment()
    {
        TerminalSettingsData settings = promptStore.LoadSettings();
        return BuildChildEnvironment(
            getPort(),
            Environment.GetEnvironmentVariable("PATH"),
            Environment.GetEnvironmentVariable("X3_EXE"),
            Environment.GetEnvironmentVariable("AGENT_MONKEY_EXTRA_PATH"),
            GetAssemblyDirectory(),
            settings.ExtraPathDirs);
    }

    internal static Dictionary<string, string> BuildChildEnvironment(
        int port,
        string? currentPath,
        string? x3ExeEnv,
        string? extraPathEnv,
        string? assemblyDirectory,
        IReadOnlyList<string>? configuredExtraDirs)
    {
        string portText = port.ToString(CultureInfo.InvariantCulture);
        var env = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
        {
            [AgentMonkeyServer.PortEnvironmentVariable] = portText,
            ["AGENT_MONKEY_URL"] = "http://127.0.0.1:" + portText,
        };
        string? enrichedPath = BuildChildPath(
            currentPath,
            x3ExeEnv,
            extraPathEnv,
            assemblyDirectory,
            configuredExtraDirs);
        if (!string.IsNullOrWhiteSpace(enrichedPath))
        {
            env["PATH"] = enrichedPath!;
        }

        return env;
    }

    internal static string? BuildChildPath(
        string? currentPath,
        string? x3ExeEnv,
        string? extraPathEnv,
        string? assemblyDirectory,
        IReadOnlyList<string>? configuredExtraDirs,
        Func<string, bool>? directoryExists = null,
        Func<string, bool>? fileExists = null,
        Func<string, IEnumerable<string>>? getSubdirectories = null,
        string? localAppData = null,
        string? userProfile = null)
    {
        Func<string, bool> dirExists = directoryExists ?? Directory.Exists;
        Func<string, bool> existsFile = fileExists ?? File.Exists;
        Func<string, IEnumerable<string>> subDirs = getSubdirectories ?? (d =>
        {
            try
            {
                return Directory.Exists(d) ? Directory.EnumerateDirectories(d) : Array.Empty<string>();
            }
            catch
            {
                return Array.Empty<string>();
            }
        });

        var existingSet = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var currentSegments = new List<string>();
        foreach (string seg in (currentPath ?? string.Empty).Split(';', StringSplitOptions.RemoveEmptyEntries))
        {
            string trimmed = seg.Trim().Trim('"');
            if (trimmed.Length > 0)
            {
                currentSegments.Add(trimmed);
                existingSet.Add(trimmed.TrimEnd('\\', '/'));
            }
        }

        var prepended = new List<string>();
        void TryPrependDir(string? rawDir)
        {
            string candidate = (rawDir ?? string.Empty).Trim().Trim('"');
            if (candidate.Length == 0 || !dirExists(candidate))
            {
                return;
            }

            string key = candidate.TrimEnd('\\', '/');
            if (existingSet.Add(key))
            {
                prepended.Add(candidate);
            }
        }

        // 1. Explicit X3_EXE env var (file path or directory)
        if (!string.IsNullOrWhiteSpace(x3ExeEnv))
        {
            string cleaned = x3ExeEnv!.Trim().Trim('"');
            if (existsFile(cleaned))
            {
                TryPrependDir(Path.GetDirectoryName(cleaned));
            }
            else if (dirExists(cleaned))
            {
                TryPrependDir(cleaned);
            }
        }

        // 2. User-configured extra_path_dirs from terminal-settings.json and AGENT_MONKEY_EXTRA_PATH
        if (configuredExtraDirs is not null)
        {
            foreach (string dir in configuredExtraDirs)
            {
                TryPrependDir(dir);
            }
        }

        if (!string.IsNullOrWhiteSpace(extraPathEnv))
        {
            foreach (string dir in extraPathEnv!.Split(';', StringSplitOptions.RemoveEmptyEntries))
            {
                TryPrependDir(dir);
            }
        }

        // 3. Sibling installed Altium extension folders containing x3.exe (e.g. Extensions\<ext>\ or Extensions\<ext>\bin\)
        if (!string.IsNullOrWhiteSpace(assemblyDirectory))
        {
            string? extensionsRoot = Path.GetDirectoryName(assemblyDirectory!.TrimEnd('\\', '/'));
            if (!string.IsNullOrWhiteSpace(extensionsRoot) && dirExists(extensionsRoot!))
            {
                foreach (string sibling in subDirs(extensionsRoot!))
                {
                    if (existsFile(Path.Combine(sibling, "x3.exe")))
                    {
                        TryPrependDir(sibling);
                    }

                    string binDir = Path.Combine(sibling, "bin");
                    if (existsFile(Path.Combine(binDir, "x3.exe")))
                    {
                        TryPrependDir(binDir);
                    }
                }
            }
        }

        // 4. Standard user CLI directories containing x3.exe (or user-local bin dirs)
        string local = localAppData ?? Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string profile = userProfile ?? Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        if (!string.IsNullOrWhiteSpace(local))
        {
            TryPrependDir(Path.Combine(local, "x3", "bin"));
            TryPrependDir(Path.Combine(local, "AgentMonkey", "bin"));
        }

        if (!string.IsNullOrWhiteSpace(profile))
        {
            TryPrependDir(Path.Combine(profile, ".local", "bin"));
            TryPrependDir(Path.Combine(profile, ".cargo", "bin"));
        }

        if (prepended.Count == 0)
        {
            return null;
        }

        prepended.AddRange(currentSegments);
        return string.Join(";", prepended);
    }

    private static string? GetAssemblyDirectory()
    {
        try
        {
            string location = typeof(TerminalSessionManager).Assembly.Location;
            return string.IsNullOrWhiteSpace(location) ? null : Path.GetDirectoryName(location);
        }
        catch
        {
            return null;
        }
    }

    private void PruneStaleExitedSessions()
    {
        DateTimeOffset cutoff = DateTimeOffset.UtcNow - DetachedExitedRetention;
        foreach (KeyValuePair<string, TerminalSession> kv in sessions.ToArray())
        {
            TerminalSession s = kv.Value;
            if (!s.HasExited || s.HasAttachedClient)
            {
                continue;
            }

            DateTimeOffset inactiveSince = s.DetachedAtUtc ?? s.ExitedAtUtc ?? s.CreatedAtUtc;
            if (inactiveSince <= cutoff && sessions.TryRemove(kv.Key, out TerminalSession? dead))
            {
                dead.Dispose();
            }
        }
    }

    private void PruneExitedDeadSessionsIfAtCapacity()
    {
        PruneStaleExitedSessions();
        if (sessions.Count < MaximumConcurrentSessions)
        {
            return;
        }

        foreach (KeyValuePair<string, TerminalSession> kv in sessions.ToArray())
        {
            if (kv.Value.HasExited && !kv.Value.HasAttachedClient)
            {
                if (sessions.TryRemove(kv.Key, out TerminalSession? dead))
                {
                    dead.Dispose();
                }
            }
        }
    }

    private async Task<TerminalContextSnapshot> BuildContextSnapshotAsync(
        CancellationToken cancellation,
        bool includeEndpoints = true)
    {
        TerminalContextSnapshot? cached;
        bool cacheFresh;
        lock (contextCacheGate)
        {
            cached = cachedContext;
            cacheFresh = cached is not null && (DateTimeOffset.UtcNow - cachedContextAtUtc) <= ContextCacheTtl;
        }

        if (cacheFresh && cached is not null && (!includeEndpoints || cached.Endpoints.Count > 0))
        {
            return cached;
        }

        Task<IReadOnlyList<DetectedMcpEndpoint>> endpointsTask = includeEndpoints
            ? SafeDetectEndpointsAsync(cancellation)
            : Task.FromResult<IReadOnlyList<DetectedMcpEndpoint>>(cached?.Endpoints ?? Array.Empty<DetectedMcpEndpoint>());

        Task<TerminalContextSnapshot?> providerTask = contextProvider is not null
            ? ProbeContextWithTimeoutAsync(contextProvider, ContextProbeTimeout, cancellation)
            : Task.FromResult<TerminalContextSnapshot?>(null);

        await Task.WhenAll(endpointsTask, providerTask).ConfigureAwait(false);
        IReadOnlyList<DetectedMcpEndpoint> endpoints = endpointsTask.Result;
        TerminalContextSnapshot? live = providerTask.Result;

        if (live is not null)
        {
            TerminalContextSnapshot snapshot = live with { Endpoints = endpoints };
            lock (contextCacheGate)
            {
                cachedContext = snapshot;
                cachedContextAtUtc = DateTimeOffset.UtcNow;
            }

            return snapshot;
        }

        if (cached is not null)
        {
            return cached with { Endpoints = endpoints.Count > 0 ? endpoints : cached.Endpoints };
        }

        return new TerminalContextSnapshot(
            identity.HostVersion,
            ProjectPath: null,
            DocumentPath: null,
            DocumentKind: null,
            SelectionCount: 0,
            Theme: SafeCachedTheme(),
            Endpoints: endpoints);
    }

    private async Task<IReadOnlyList<DetectedMcpEndpoint>> SafeDetectEndpointsAsync(CancellationToken cancellation)
    {
        try
        {
            return await TerminalCliCatalog
                .DetectLocalMcpEndpointsAsync(getPort(), cancellation)
                .ConfigureAwait(false);
        }
        catch
        {
            return Array.Empty<DetectedMcpEndpoint>();
        }
    }

    private async Task<TerminalContextSnapshot?> ProbeContextWithTimeoutAsync(
        Func<CancellationToken, Task<TerminalContextSnapshot>> provider,
        TimeSpan timeout,
        CancellationToken cancellation)
    {
        using var linked = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
        linked.CancelAfter(timeout);
        try
        {
            Task<TerminalContextSnapshot> probeTask = provider(linked.Token);
            Task completed = await Task.WhenAny(probeTask, Task.Delay(timeout, linked.Token)).ConfigureAwait(false);
            if (completed == probeTask)
            {
                linked.Cancel();
                return await probeTask.ConfigureAwait(false);
            }

            _ = probeTask.ContinueWith(static t => _ = t.Exception, TaskContinuationOptions.OnlyOnFaulted);
            log("terminal context probe timed out after " + ((int)timeout.TotalMilliseconds).ToString(CultureInfo.InvariantCulture) + " ms; using cached/fallback context.");
            return null;
        }
        catch (OperationCanceledException)
        {
            return null;
        }
        catch (Exception ex)
        {
            log("terminal context probe failed: " + ex.Message);
            return null;
        }
    }

    private string SafeCachedTheme()
    {
        if (themeProvider is not null)
        {
            try
            {
                return string.Equals(themeProvider(), "light", StringComparison.OrdinalIgnoreCase) ? "light" : "dark";
            }
            catch
            {
            }
        }

        lock (contextCacheGate)
        {
            if (cachedContext is not null)
            {
                return string.Equals(cachedContext.Theme, "light", StringComparison.OrdinalIgnoreCase) ? "light" : "dark";
            }
        }

        return "dark";
    }

    private async Task<string> ResolveThemeAsync(CancellationToken cancellation)
    {
        if (themeProvider is not null)
        {
            return SafeCachedTheme();
        }

        if (contextProvider is null)
        {
            return "dark";
        }

        TerminalContextSnapshot? live = await ProbeContextWithTimeoutAsync(contextProvider, ThemeProbeTimeout, cancellation).ConfigureAwait(false);
        if (live is not null)
        {
            return string.Equals(live.Theme, "light", StringComparison.OrdinalIgnoreCase) ? "light" : "dark";
        }

        return SafeCachedTheme();
    }

    private HttpResponse? RequireExactOrigin(HttpRequest request, Func<int, string, string, HttpResponse> error)
    {
        string expected = "http://127.0.0.1:" + getPort().ToString(CultureInfo.InvariantCulture);
        string? origin = request.Header("Origin");
        if (string.IsNullOrEmpty(origin) || !string.Equals(origin, expected, StringComparison.Ordinal))
        {
            return error(403, "bad_origin", "Terminal control requests require exact Origin: " + expected + ".");
        }

        return null;
    }

    private static HttpResponse ServeVendoredAsset(string method, string name, Func<int, string, string, HttpResponse> error)
    {
        (byte[]? bytes, string contentType) = name switch
        {
            "xterm.min.js" => (XtermJs.Value, "application/javascript; charset=utf-8"),
            "addon-fit.min.js" => (FitAddonJs.Value, "application/javascript; charset=utf-8"),
            "xterm.css" => (XtermCss.Value, "text/css; charset=utf-8"),
            _ => ((byte[]?)null, string.Empty),
        };

        if (bytes is null)
        {
            return error(404, "not_found", "Unknown terminal asset '" + name + "'.");
        }

        return string.Equals(method, "HEAD", StringComparison.Ordinal)
            ? new HttpResponse(200, Array.Empty<byte>(), contentType)
            : new HttpResponse(200, bytes, contentType);
    }

    private static void ApplySecurityHeaders(HttpResponse response, int port)
    {
        response.ExtraHeaders["Content-Security-Policy"] = TerminalHtmlRenderer.BuildContentSecurityPolicy(port);
        response.ExtraHeaders["X-Frame-Options"] = "DENY";
    }

    private static bool TryExtractWebSocketSessionId(string path, out string sessionId)
    {
        sessionId = string.Empty;
        string clean = StripQuery(path);
        if (!clean.StartsWith(RoutePrefix, StringComparison.Ordinal) ||
            !clean.EndsWith("/ws", StringComparison.Ordinal))
        {
            return false;
        }

        string middle = clean.Substring(RoutePrefix.Length, clean.Length - RoutePrefix.Length - "/ws".Length);
        if (middle.Length == 0 || middle.IndexOf('/') >= 0)
        {
            return false;
        }

        sessionId = middle;
        return true;
    }

    private static bool IsGetOrHead(string method) =>
        string.Equals(method, "GET", StringComparison.Ordinal) ||
        string.Equals(method, "HEAD", StringComparison.Ordinal);

    private static HttpResponse MethodNotAllowed(string path, string allow, Func<int, string, string, HttpResponse> error)
    {
        HttpResponse response = error(405, "method_not_allowed", path + " accepts " + allow + " only.");
        response.ExtraHeaders["Allow"] = allow;
        return response;
    }

    private static byte[] LoadVendoredAsset(string fileName)
    {
        string? assemblyDir = Path.GetDirectoryName(typeof(TerminalSessionManager).Assembly.Location);
        string[] candidates =
        {
            !string.IsNullOrWhiteSpace(assemblyDir) ? Path.Combine(assemblyDir, "terminal", fileName) : string.Empty,
            Path.Combine(AppContext.BaseDirectory, "terminal", fileName),
        };

        foreach (string candidate in candidates)
        {
            if (!string.IsNullOrWhiteSpace(candidate) && File.Exists(candidate))
            {
                return File.ReadAllBytes(candidate);
            }
        }

        throw new FileNotFoundException("Missing vendored terminal asset '" + fileName + "' under terminal/.", fileName);
    }

    private static string StripQuery(string target)
    {
        int q = target.IndexOf('?');
        return q < 0 ? target : target.Substring(0, q);
    }

    private static string? GetQueryValue(string query, string key)
    {
        if (string.IsNullOrEmpty(query))
        {
            return null;
        }

        string trimmed = query[0] == '?' ? query.Substring(1) : query;
        foreach (string pair in trimmed.Split('&', StringSplitOptions.RemoveEmptyEntries))
        {
            int eq = pair.IndexOf('=');
            string k = eq < 0 ? pair : pair.Substring(0, eq);
            if (string.Equals(k, key, StringComparison.OrdinalIgnoreCase))
            {
                if (eq < 0)
                {
                    return string.Empty;
                }

                try
                {
                    return Uri.UnescapeDataString(pair.Substring(eq + 1));
                }
                catch (UriFormatException)
                {
                    return null;
                }
            }
        }

        return null;
    }

    private static bool TryParseQueryFlag(string target, string key)
    {
        string? raw = GetQueryValue(target, key);
        if (raw is null)
        {
            return false;
        }

        return string.Equals(raw, "1", StringComparison.Ordinal) ||
            string.Equals(raw, "true", StringComparison.OrdinalIgnoreCase);
    }

    private static long? TryParseQueryInt64(string target, string key)
    {
        string? raw = GetQueryValue(target, key);
        if (string.IsNullOrWhiteSpace(raw))
        {
            return null;
        }

        return long.TryParse(raw, NumberStyles.Integer, CultureInfo.InvariantCulture, out long value) && value >= 0
            ? value
            : null;
    }

    private static bool FixedTimeEquals(string a, string b)
    {
        byte[] aBytes = Encoding.UTF8.GetBytes(a);
        byte[] bBytes = Encoding.UTF8.GetBytes(b);
        return aBytes.Length == bBytes.Length && CryptographicOperations.FixedTimeEquals(aBytes, bBytes);
    }

    private static string NewRandomHex(int byteCount)
    {
        byte[] bytes = new byte[byteCount];
        RandomNumberGenerator.Fill(bytes);
        return Convert.ToHexString(bytes).ToLowerInvariant();
    }

    private void ThrowIfDisposed()
    {
        if (Volatile.Read(ref disposed) != 0)
        {
            throw new ObjectDisposedException(nameof(TerminalSessionManager));
        }
    }

    private readonly struct OutboundFrame
    {
        public OutboundFrame(byte[] payload, WebSocketMessageType messageType)
        {
            Payload = payload;
            MessageType = messageType;
        }

        public byte[] Payload { get; }
        public WebSocketMessageType MessageType { get; }
    }

    private sealed class ClientConnection
    {
        private int closed;

        public ClientConnection(long attachmentId, WebSocket socket, CancellationToken stoppingToken)
        {
            AttachmentId = attachmentId;
            Socket = socket;
            Cts = CancellationTokenSource.CreateLinkedTokenSource(stoppingToken);
            Outbound = Channel.CreateBounded<OutboundFrame>(new BoundedChannelOptions(OutboundChannelCapacity)
            {
                SingleReader = true,
                SingleWriter = false,
                FullMode = BoundedChannelFullMode.Wait,
            });
        }

        public long AttachmentId { get; }
        public WebSocket Socket { get; }
        public CancellationTokenSource Cts { get; }
        public Channel<OutboundFrame> Outbound { get; }
        public bool ExitSent { get; set; }

        public bool TryEnqueue(OutboundFrame frame)
        {
            if (Volatile.Read(ref closed) != 0)
            {
                return false;
            }

            if (Outbound.Writer.TryWrite(frame))
            {
                return true;
            }

            // Consumer is stalled and filled the bounded queue; drop the slow client
            // so the ConPTY output pump never blocks and the client can cleanly reconnect.
            Abort();
            return false;
        }

        public void Abort()
        {
            if (Interlocked.Exchange(ref closed, 1) != 0)
            {
                return;
            }

            Outbound.Writer.TryComplete();
            try
            {
                Cts.Cancel();
            }
            catch
            {
            }

            try
            {
                Socket.Abort();
            }
            catch
            {
            }
        }

        public void MarkClosing()
        {
            Interlocked.Exchange(ref closed, 1);
            Outbound.Writer.TryComplete();
        }
    }

    private sealed class TerminalSession : IDisposable
    {
        private readonly ConPtyProcess pty;
        private readonly Action<string> log;
        private readonly CancellationTokenSource pumpCts = new();
        private readonly object stateGate = new();
        private readonly Queue<byte[]> historyChunks = new();
        private int historyBytes;
        private long totalOutputBytes;
        private long nextAttachmentId;
        private long activeAttachmentId;
        private ClientConnection? activeConnection;
        private bool exitRecorded;
        private int? recordedExitCode;
        private DateTimeOffset? exitedAtUtc;
        private DateTimeOffset? detachedAtUtc;
        private int disposed;

        public TerminalSession(
            string sessionId,
            string nonce,
            string cliId,
            string workingDirectory,
            ConPtyProcess pty,
            Action<string> log)
        {
            SessionId = sessionId;
            Nonce = nonce;
            CliId = cliId;
            WorkingDirectory = workingDirectory;
            CreatedAtUtc = DateTimeOffset.UtcNow;
            this.pty = pty;
            this.log = log;
        }

        public string SessionId { get; }
        public string Nonce { get; }
        public string CliId { get; }
        public string WorkingDirectory { get; }
        public DateTimeOffset CreatedAtUtc { get; }

        public bool HasExited
        {
            get
            {
                lock (stateGate)
                {
                    return exitRecorded || pty.HasExited;
                }
            }
        }

        public int? ExitCode
        {
            get
            {
                lock (stateGate)
                {
                    return recordedExitCode;
                }
            }
        }

        public DateTimeOffset? ExitedAtUtc
        {
            get
            {
                lock (stateGate)
                {
                    return exitedAtUtc;
                }
            }
        }

        public DateTimeOffset? DetachedAtUtc
        {
            get
            {
                lock (stateGate)
                {
                    return detachedAtUtc;
                }
            }
        }

        public long TotalOutputBytes
        {
            get
            {
                lock (stateGate)
                {
                    return totalOutputBytes;
                }
            }
        }

        public bool HasAttachedClient
        {
            get
            {
                lock (stateGate)
                {
                    return activeAttachmentId != 0;
                }
            }
        }

        public long ActiveAttachmentId
        {
            get
            {
                lock (stateGate)
                {
                    return activeAttachmentId;
                }
            }
        }

        public bool TryAcquireClient(bool takeover, out long attachmentId)
        {
            ClientConnection? superseded = null;
            lock (stateGate)
            {
                if (Volatile.Read(ref disposed) != 0)
                {
                    attachmentId = 0;
                    return false;
                }

                if (activeAttachmentId != 0)
                {
                    if (!takeover)
                    {
                        attachmentId = 0;
                        return false;
                    }

                    superseded = activeConnection;
                    activeConnection = null;
                }

                attachmentId = ++nextAttachmentId;
                activeAttachmentId = attachmentId;
                detachedAtUtc = null;
            }

            if (superseded is not null)
            {
                log("terminal session " + SessionId + " client superseded by takeover.");
                superseded.Abort();
            }

            return true;
        }

        public void ReleaseUnstartedAttachment(long attachmentId)
        {
            lock (stateGate)
            {
                if (activeAttachmentId == attachmentId && activeConnection is null)
                {
                    activeAttachmentId = 0;
                    detachedAtUtc = DateTimeOffset.UtcNow;
                }
            }
        }

        public void DetachClient()
        {
            ClientConnection? existing;
            lock (stateGate)
            {
                existing = activeConnection;
                activeConnection = null;
                if (activeAttachmentId != 0)
                {
                    activeAttachmentId = 0;
                    detachedAtUtc = DateTimeOffset.UtcNow;
                }
            }

            existing?.Abort();
        }

        public void StartPump()
        {
            _ = Task.Run(async () =>
            {
                try
                {
                    await pty.ReadOutputLoopAsync(OnPtyOutputAsync, pumpCts.Token).ConfigureAwait(false);
                }
                catch (Exception ex) when (ex is OperationCanceledException or ObjectDisposedException)
                {
                }
                catch (Exception ex)
                {
                    log("terminal output pump error (" + SessionId + "): " + ex.Message);
                }

                int exitCode = 0;
                try
                {
                    Task<int> exitTask = pty.ExitedTask;
                    Task completed = await Task.WhenAny(exitTask, Task.Delay(500)).ConfigureAwait(false);
                    if (completed == exitTask)
                    {
                        exitCode = await exitTask.ConfigureAwait(false);
                    }
                }
                catch
                {
                }

                RecordExit(exitCode);
            });
        }

        public async Task RunWebSocketAsync(
            WebSocket socket,
            long attachmentId,
            long? sinceOffset,
            CancellationToken stoppingToken)
        {
            var conn = new ClientConnection(attachmentId, socket, stoppingToken);
            bool attached = false;
            lock (stateGate)
            {
                if (Volatile.Read(ref disposed) == 0 && activeAttachmentId == attachmentId)
                {
                    long streamEnd = totalOutputBytes;
                    long windowStart = streamEnd - historyBytes;
                    byte[] replay;
                    long syncOffset;
                    bool reset;

                    if (sinceOffset.HasValue && sinceOffset.Value >= windowStart && sinceOffset.Value <= streamEnd)
                    {
                        replay = FlattenHistoryFromLocked(sinceOffset.Value);
                        syncOffset = sinceOffset.Value;
                        reset = false;
                    }
                    else
                    {
                        replay = FlattenHistoryLocked();
                        if (windowStart > 0 && replay.Length > 0)
                        {
                            replay = TrimLeadingUtf8ContinuationBytes(replay);
                        }

                        syncOffset = streamEnd - replay.Length;
                        reset = sinceOffset.HasValue;
                    }

                    byte[] syncJson = Encoding.UTF8.GetBytes(
                        JsonSerializer.Serialize(new { type = "sync", offset = syncOffset, reset, attachment_id = attachmentId }));
                    conn.TryEnqueue(new OutboundFrame(syncJson, WebSocketMessageType.Text));

                    if (replay.Length > 0)
                    {
                        conn.TryEnqueue(new OutboundFrame(replay, WebSocketMessageType.Binary));
                    }

                    if (exitRecorded)
                    {
                        int code = recordedExitCode ?? 0;
                        byte[] exitJson = Encoding.UTF8.GetBytes(
                            JsonSerializer.Serialize(new { type = "exit", code }));
                        conn.TryEnqueue(new OutboundFrame(exitJson, WebSocketMessageType.Text));
                        conn.ExitSent = true;
                    }

                    activeConnection = conn;
                    attached = true;
                }
            }

            if (!attached)
            {
                conn.Abort();
                conn.Cts.Dispose();
                return;
            }

            Task writerTask = WriterLoopAsync(conn);
            try
            {
                await ReceiveLoopAsync(conn).ConfigureAwait(false);
            }
            catch (Exception ex) when (ex is WebSocketException or IOException or OperationCanceledException or ObjectDisposedException)
            {
            }
            finally
            {
                conn.MarkClosing();

                // Release ownership immediately before waiting for the writer loop to unwind
                // so a fast client reconnect does not falsely observe attached=true.
                lock (stateGate)
                {
                    if (activeAttachmentId == attachmentId)
                    {
                        activeAttachmentId = 0;
                        if (ReferenceEquals(activeConnection, conn))
                        {
                            activeConnection = null;
                        }

                        detachedAtUtc = DateTimeOffset.UtcNow;
                    }
                    else if (ReferenceEquals(activeConnection, conn))
                    {
                        activeConnection = null;
                    }
                }

                bool writerFinished = false;
                try
                {
                    Task finished = await Task.WhenAny(writerTask, Task.Delay(500)).ConfigureAwait(false);
                    writerFinished = finished == writerTask;
                }
                catch
                {
                }

                if (writerFinished)
                {
                    try
                    {
                        if (socket.State == WebSocketState.CloseReceived)
                        {
                            using var closeCts = new CancellationTokenSource(TimeSpan.FromSeconds(1));
                            await socket.CloseOutputAsync(WebSocketCloseStatus.NormalClosure, "closing", closeCts.Token).ConfigureAwait(false);
                        }
                        else if (socket.State == WebSocketState.Open)
                        {
                            using var closeCts = new CancellationTokenSource(TimeSpan.FromSeconds(1));
                            await socket.CloseAsync(WebSocketCloseStatus.NormalClosure, "closing", closeCts.Token).ConfigureAwait(false);
                        }
                    }
                    catch
                    {
                    }

                    conn.Cts.Dispose();
                }
                else
                {
                    conn.Abort();
                    _ = writerTask.ContinueWith(
                        static (t, state) =>
                        {
                            _ = t.Exception;
                            try { ((CancellationTokenSource)state!).Dispose(); } catch { }
                        },
                        conn.Cts,
                        CancellationToken.None,
                        TaskContinuationOptions.ExecuteSynchronously,
                        TaskScheduler.Default);
                }
            }
        }

        private async Task WriterLoopAsync(ClientConnection conn)
        {
            CancellationToken ct = conn.Cts.Token;
            try
            {
                while (await conn.Outbound.Reader.WaitToReadAsync(ct).ConfigureAwait(false))
                {
                    while (conn.Outbound.Reader.TryRead(out OutboundFrame frame))
                    {
                        if (conn.Socket.State == WebSocketState.CloseReceived || conn.Socket.State == WebSocketState.CloseSent || conn.Socket.State == WebSocketState.Closed)
                        {
                            return;
                        }

                        if (conn.Socket.State != WebSocketState.Open)
                        {
                            conn.Abort();
                            return;
                        }

                        using var sendCts = CancellationTokenSource.CreateLinkedTokenSource(ct);
                        sendCts.CancelAfter(WebSocketSendTimeout);
                        await conn.Socket.SendAsync(
                            new ArraySegment<byte>(frame.Payload),
                            frame.MessageType,
                            endOfMessage: true,
                            sendCts.Token).ConfigureAwait(false);
                    }
                }
            }
            catch (Exception ex) when (ex is WebSocketException or IOException or OperationCanceledException or ObjectDisposedException or InvalidOperationException)
            {
                conn.Abort();
            }
        }

        private async Task ReceiveLoopAsync(ClientConnection conn)
        {
            WebSocket socket = conn.Socket;
            CancellationToken cancellation = conn.Cts.Token;
            byte[] buffer = new byte[4096];
            using var ms = new MemoryStream();

            while (!cancellation.IsCancellationRequested && socket.State == WebSocketState.Open)
            {
                ms.SetLength(0);
                bool oversized = false;
                long totalMessageBytes = 0;
                WebSocketReceiveResult result;
                do
                {
                    result = await socket.ReceiveAsync(new ArraySegment<byte>(buffer), cancellation).ConfigureAwait(false);
                    if (result.MessageType == WebSocketMessageType.Close)
                    {
                        return;
                    }

                    totalMessageBytes += result.Count;
                    if (!oversized && totalMessageBytes > MaxClientMessageBytes)
                    {
                        oversized = true;
                        ms.SetLength(0);
                    }

                    if (oversized)
                    {
                        if (totalMessageBytes > MaxDrainOversizedMessageBytes)
                        {
                            return;
                        }
                    }
                    else
                    {
                        ms.Write(buffer, 0, result.Count);
                    }
                }
                while (!result.EndOfMessage);

                if (oversized)
                {
                    byte[] errJson = Encoding.UTF8.GetBytes(JsonSerializer.Serialize(new
                    {
                        type = "error",
                        code = "message_too_large",
                        message = "Terminal input message exceeded 512 KB limit and was ignored.",
                    }));
                    conn.TryEnqueue(new OutboundFrame(errJson, WebSocketMessageType.Text));
                    continue;
                }

                if (result.MessageType == WebSocketMessageType.Binary)
                {
                    pty.WriteInput(ms.ToArray());
                }
                else if (result.MessageType == WebSocketMessageType.Text)
                {
                    HandleClientControlMessage(conn, ms.ToArray());
                }
            }
        }

        private void HandleClientControlMessage(ClientConnection conn, byte[] utf8Bytes)
        {
            try
            {
                using JsonDocument doc = JsonDocument.Parse(utf8Bytes);
                JsonElement root = doc.RootElement;
                if (root.ValueKind != JsonValueKind.Object ||
                    !root.TryGetProperty("type", out JsonElement typeEl) ||
                    typeEl.ValueKind != JsonValueKind.String)
                {
                    return;
                }

                string? type = typeEl.GetString();
                if (string.Equals(type, "ping", StringComparison.Ordinal))
                {
                    byte[] pong = Encoding.UTF8.GetBytes("{\"type\":\"pong\"}");
                    conn.TryEnqueue(new OutboundFrame(pong, WebSocketMessageType.Text));
                }
                else if (string.Equals(type, "input", StringComparison.Ordinal))
                {
                    if (root.TryGetProperty("data", out JsonElement dataEl) && dataEl.ValueKind == JsonValueKind.String)
                    {
                        string? text = dataEl.GetString();
                        if (!string.IsNullOrEmpty(text))
                        {
                            pty.WriteInput(Encoding.UTF8.GetBytes(text));
                        }
                    }
                }
                else if (string.Equals(type, "resize", StringComparison.Ordinal))
                {
                    if (root.TryGetProperty("cols", out JsonElement cEl) && cEl.ValueKind == JsonValueKind.Number && cEl.TryGetInt32(out int cols) &&
                        root.TryGetProperty("rows", out JsonElement rEl) && rEl.ValueKind == JsonValueKind.Number && rEl.TryGetInt32(out int rows))
                    {
                        pty.Resize((short)Math.Clamp(cols, 2, 500), (short)Math.Clamp(rows, 1, 200));
                    }
                }
                else if (string.Equals(type, "interrupt", StringComparison.Ordinal))
                {
                    pty.SendInterrupt();
                }
            }
            catch (JsonException)
            {
            }
        }

        private Task OnPtyOutputAsync(byte[] chunk, int count)
        {
            if (count <= 0)
            {
                return Task.CompletedTask;
            }

            byte[] payload = count == chunk.Length ? chunk : chunk.AsSpan(0, count).ToArray();
            ClientConnection? target;
            lock (stateGate)
            {
                AppendHistoryLocked(payload);
                target = activeConnection;
            }

            // Non-blocking enqueue onto the client's bounded channel; a slow or stalled
            // WebSocket client is aborted inside TryEnqueue rather than stalling the PTY pipe.
            target?.TryEnqueue(new OutboundFrame(payload, WebSocketMessageType.Binary));
            return Task.CompletedTask;
        }

        private void RecordExit(int exitCode)
        {
            ClientConnection? target = null;
            bool shouldSend = false;
            lock (stateGate)
            {
                if (!exitRecorded)
                {
                    exitRecorded = true;
                    recordedExitCode = exitCode;
                    exitedAtUtc = DateTimeOffset.UtcNow;
                }

                if (activeConnection is not null && !activeConnection.ExitSent)
                {
                    activeConnection.ExitSent = true;
                    target = activeConnection;
                    shouldSend = true;
                }
            }

            if (shouldSend && target is not null)
            {
                byte[] exitJson = Encoding.UTF8.GetBytes(JsonSerializer.Serialize(new { type = "exit", code = exitCode }));
                target.TryEnqueue(new OutboundFrame(exitJson, WebSocketMessageType.Text));
            }
        }

        private void AppendHistoryLocked(byte[] chunk)
        {
            historyChunks.Enqueue(chunk);
            historyBytes += chunk.Length;
            totalOutputBytes += chunk.Length;
            while (historyBytes > OutputHistoryCapacity && historyChunks.Count > 1)
            {
                byte[] dropped = historyChunks.Dequeue();
                historyBytes -= dropped.Length;
            }
        }

        private byte[] FlattenHistoryLocked()
        {
            if (historyBytes == 0)
            {
                return Array.Empty<byte>();
            }

            byte[] merged = new byte[historyBytes];
            int offset = 0;
            foreach (byte[] chunk in historyChunks)
            {
                Buffer.BlockCopy(chunk, 0, merged, offset, chunk.Length);
                offset += chunk.Length;
            }

            return merged;
        }

        private byte[] FlattenHistoryFromLocked(long fromOffset)
        {
            long windowStart = totalOutputBytes - historyBytes;
            long skip = Math.Max(0, fromOffset - windowStart);
            int remaining = (int)Math.Max(0, historyBytes - skip);
            if (remaining == 0)
            {
                return Array.Empty<byte>();
            }

            byte[] merged = new byte[remaining];
            long cursor = 0;
            int writePos = 0;
            foreach (byte[] chunk in historyChunks)
            {
                long chunkEnd = cursor + chunk.Length;
                if (chunkEnd > skip)
                {
                    int chunkStart = (int)Math.Max(0, skip - cursor);
                    int copyLen = chunk.Length - chunkStart;
                    Buffer.BlockCopy(chunk, chunkStart, merged, writePos, copyLen);
                    writePos += copyLen;
                }

                cursor = chunkEnd;
            }

            return merged;
        }

        private static byte[] TrimLeadingUtf8ContinuationBytes(byte[] bytes)
        {
            int idx = 0;
            while (idx < bytes.Length && (bytes[idx] & 0xC0) == 0x80)
            {
                idx++;
            }

            if (idx == 0)
            {
                return bytes;
            }

            if (idx >= bytes.Length)
            {
                return Array.Empty<byte>();
            }

            byte[] trimmed = new byte[bytes.Length - idx];
            Buffer.BlockCopy(bytes, idx, trimmed, 0, trimmed.Length);
            return trimmed;
        }

        public void Dispose()
        {
            if (Interlocked.Exchange(ref disposed, 1) != 0)
            {
                return;
            }

            pumpCts.Cancel();
            ClientConnection? target;
            lock (stateGate)
            {
                target = activeConnection;
                activeConnection = null;
                activeAttachmentId = 0;
            }

            target?.Abort();
            pty.Dispose();
            pumpCts.Dispose();
        }
    }
}
