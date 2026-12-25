using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using AgentMonkey.Core.Reports;

namespace AgentMonkey.Core.Http;

/// <summary>One read-only navigation request sent from an embedded WebView report.</summary>
public sealed record ViewProbeRequest(
    string Action,
    string DocumentPath,
    IReadOnlyList<string> ObjectIds,
    string? NetName,
    string? ViolationId,
    string? Designator = null,
    IReadOnlyList<string>? Designators = null,
    string? Pin = null,
    string? TargetKind = null,
    string? ProjectPath = null,
    string? LibraryItem = null,
    bool? LibraryIsSymbol = null);

/// <summary>Outcome of executing a live read-only WebView cross-probe in Altium.</summary>
public sealed record ViewProbeResult(bool Ok, int Status, string Code, string Message);

/// <summary>One structured JSON response submitted from an interactive WebView page.</summary>
public sealed record ViewResponseRecord(
    int Sequence,
    string ResponseId,
    string Event,
    string PayloadJson,
    DateTimeOffset SubmittedAtUtc);

/// <summary>Metadata about one registered WebView report in the current session.</summary>
public sealed record RegisteredViewInfo(
    string Token,
    string Title,
    string RelativeUrl,
    string? SavedPath,
    bool ProbeEnabled,
    DateTimeOffset CreatedAtUtc);

/// <summary>
/// Thread-safe per-session registry of agent-opened HTML reports served on
/// loopback under <c>/views/&lt;token&gt;/...</c>. Each token is scoped strictly
/// to either one inline HTML payload or one local HTML file's directory, and
/// optionally binds an ephemeral 128-bit <c>probeNonce</c> for CSRF-proof
/// read-only Altium cross-probing via <c>POST /views/&lt;token&gt;/probe</c>.
/// </summary>
public sealed class DynamicViewsRegistry
{
    public const string RoutePrefix = "/views/";
    public const string NonceHeader = "X-View-Nonce";
    public const int MaximumViews = 32;
    public const int MaxResponsesPerView = 100;
    public const int MaxSubmitBodyBytes = 512 * 1024;
    public const string ViewContentSecurityPolicy =
        "default-src 'self' 'unsafe-inline' data: blob:; frame-ancestors 'none'; object-src 'none'";

    private static readonly HashSet<string> AllowedProbeActions = new(StringComparer.Ordinal)
    {
        "show_objects",
        "show_designator",
        "show_designators",
        "show_pin",
        "show_net",
        "show_violation",
        "show_library_item",
        "focus_project",
        "open_document",
    };

    private sealed class ResponseMailbox
    {
        private readonly object gate = new();
        private readonly List<ViewResponseRecord> items = new();
        private int sequence;
        private TaskCompletionSource<bool> waiter = NewWaiter();

        public ViewResponseRecord Add(string eventName, string payloadJson)
        {
            lock (gate)
            {
                sequence++;
                var rec = new ViewResponseRecord(
                    sequence,
                    "resp-" + sequence.ToString(System.Globalization.CultureInfo.InvariantCulture) + "-" + NewToken().Substring(0, 8),
                    eventName,
                    payloadJson,
                    DateTimeOffset.UtcNow);
                items.Add(rec);
                if (items.Count > MaxResponsesPerView)
                {
                    items.RemoveRange(0, items.Count - MaxResponsesPerView);
                }

                TaskCompletionSource<bool> prev = waiter;
                waiter = NewWaiter();
                prev.TrySetResult(true);
                return rec;
            }
        }

        public (IReadOnlyList<ViewResponseRecord> Items, int LatestSequence, Task<bool> NextSignal) Read(int sinceSequence, bool clear)
        {
            lock (gate)
            {
                List<ViewResponseRecord> matching = items.Where(r => r.Sequence > sinceSequence).ToList();
                if (clear && matching.Count > 0)
                {
                    items.RemoveAll(r => r.Sequence > sinceSequence);
                }

                return (matching, sequence, waiter.Task);
            }
        }

        private static TaskCompletionSource<bool> NewWaiter() =>
            new(TaskCreationOptions.RunContinuationsAsynchronously);
    }

    private sealed record ViewEntry(
        long Order,
        string Token,
        string Title,
        string? Directory,
        string EntryFile,
        string? SavedPath,
        byte[]? InlineHtmlBytes,
        bool ProbeEnabled,
        string? ProbeNonce,
        IReadOnlyDictionary<string, byte[]>? ExtraAssets,
        DateTimeOffset CreatedAtUtc,
        ResponseMailbox Mailbox);

    private readonly ConcurrentDictionary<string, ViewEntry> entries = new(StringComparer.Ordinal);
    private readonly object registerGate = new();
    private readonly Func<ViewProbeRequest, CancellationToken, Task<ViewProbeResult>>? probeHandler;
    private long nextOrder;

    public DynamicViewsRegistry(Func<ViewProbeRequest, CancellationToken, Task<ViewProbeResult>>? probeHandler = null)
    {
        this.probeHandler = probeHandler;
    }

    public static bool IsViewPath(string path) =>
        path.StartsWith(RoutePrefix, StringComparison.Ordinal);

    public string RegisterFile(string filePath, string? title = null, bool enableProbe = false)
    {
        string full = Path.GetFullPath(filePath);
        string dir = Path.GetDirectoryName(full) ?? throw new ArgumentException("File path has no parent directory.", nameof(filePath));
        string fileName = Path.GetFileName(full);
        string token = NewToken();
        string? nonce = enableProbe ? NewNonce() : null;
        string displayTitle = string.IsNullOrWhiteSpace(title) ? Path.GetFileNameWithoutExtension(fileName) : title.Trim();
        AddViewEntry(new ViewEntry(
            Interlocked.Increment(ref nextOrder),
            token,
            displayTitle,
            dir,
            fileName,
            full,
            null,
            enableProbe,
            nonce,
            null,
            DateTimeOffset.UtcNow,
            new ResponseMailbox()));
        return RoutePrefix + token + "/" + Uri.EscapeDataString(fileName);
    }

    public string RegisterInlineHtml(
        string html,
        string? title = null,
        bool enableProbe = false,
        IReadOnlyDictionary<string, byte[]>? extraAssets = null)
    {
        string token = NewToken();
        string? nonce = enableProbe ? NewNonce() : null;
        string displayTitle = string.IsNullOrWhiteSpace(title) ? "Agent Monkey Report" : title.Trim();
        AddViewEntry(new ViewEntry(
            Interlocked.Increment(ref nextOrder),
            token,
            displayTitle,
            null,
            "index.html",
            null,
            Encoding.UTF8.GetBytes(html),
            enableProbe,
            nonce,
            extraAssets,
            DateTimeOffset.UtcNow,
            new ResponseMailbox()));
        return RoutePrefix + token + "/index.html";
    }

    private void AddViewEntry(ViewEntry entry)
    {
        lock (registerGate)
        {
            entries[entry.Token] = entry;
            while (entries.Count > MaximumViews)
            {
                ViewEntry? oldest = entries.Values.OrderBy(v => v.Order).FirstOrDefault();
                if (oldest is null || !entries.TryRemove(oldest.Token, out _))
                {
                    break;
                }
            }
        }
    }

    /// <summary>Returns true when a view with <paramref name="token"/> is currently registered in this session.</summary>
    public bool HasView(string? token) =>
        !string.IsNullOrWhiteSpace(token) && entries.ContainsKey(token!);

    /// <summary>Extracts the view token from a relative URL like <c>/views/&lt;token&gt;/index.html</c>.</summary>
    public static string? ExtractToken(string? relativeOrFullUrl)
    {
        if (string.IsNullOrWhiteSpace(relativeOrFullUrl)) return null;
        int idx = relativeOrFullUrl.IndexOf(RoutePrefix, StringComparison.Ordinal);
        if (idx < 0) return null;
        string rest = relativeOrFullUrl.Substring(idx + RoutePrefix.Length);
        int slash = rest.IndexOf('/');
        string tok = slash < 0 ? rest : rest.Substring(0, slash);
        return tok.Length > 0 ? tok : null;
    }

    /// <summary>Reads buffered interactive responses for a view, optionally long-polling off-UI up to <paramref name="waitMs"/>.</summary>
    public async Task<(IReadOnlyList<ViewResponseRecord> Responses, int LatestSequence, bool TimedOut)> WaitForResponsesAsync(
        string token,
        int sinceSequence,
        int waitMs,
        bool clear,
        CancellationToken cancellation)
    {
        if (!entries.TryGetValue(token, out ViewEntry? entry))
        {
            throw AgentMonkey.Core.Operations.OperationException.NotFound("view_not_found", "No registered WebView exists for view_token " + token + ".");
        }

        (IReadOnlyList<ViewResponseRecord> initial, int latest, Task<bool> signal) = entry.Mailbox.Read(sinceSequence, clear);
        if (initial.Count > 0 || waitMs <= 0)
        {
            return (initial, latest, false);
        }

        using var cts = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
        Task delay = Task.Delay(Math.Min(waitMs, 25000), cts.Token);
        Task completed = await Task.WhenAny(signal, delay).ConfigureAwait(false);
        cts.Cancel();

        if (completed == signal)
        {
            (IReadOnlyList<ViewResponseRecord> arrived, int latestAfter, _) = entry.Mailbox.Read(sinceSequence, clear);
            return (arrived, latestAfter, false);
        }

        cancellation.ThrowIfCancellationRequested();
        (IReadOnlyList<ViewResponseRecord> finalRead, int latestFinal, _) = entry.Mailbox.Read(sinceSequence, clear);
        return (finalRead, latestFinal, finalRead.Count == 0);
    }

    /// <summary>Implements <c>get_webview_responses</c> completely off Altium's UI thread.</summary>
    public async Task WriteResponsesOperationAsync(JsonElement input, Utf8JsonWriter output, CancellationToken cancellation)
    {
        string token = input.TryGetProperty("view_token", out JsonElement tokEl) && tokEl.ValueKind == JsonValueKind.String
            ? (tokEl.GetString() ?? string.Empty).Trim()
            : string.Empty;
        int sinceSeq = input.TryGetProperty("since_sequence", out JsonElement sEl) && sEl.ValueKind == JsonValueKind.Number
            ? sEl.GetInt32()
            : 0;
        int waitMs = input.TryGetProperty("wait_ms", out JsonElement wEl) && wEl.ValueKind == JsonValueKind.Number
            ? wEl.GetInt32()
            : 0;
        bool clear = input.TryGetProperty("clear", out JsonElement cEl) && cEl.ValueKind == JsonValueKind.True;

        (IReadOnlyList<ViewResponseRecord> responses, int latestSeq, bool timedOut) =
            await WaitForResponsesAsync(token, sinceSeq, waitMs, clear, cancellation).ConfigureAwait(false);

        output.WriteStartObject();
        output.WriteString("type", "agent_monkey.webview_responses");
        output.WriteString("version", "a0");
        output.WriteString("source", "live");
        output.WriteString("view_token", token);
        output.WriteNumber("latest_sequence", latestSeq);
        output.WriteBoolean("timed_out", timedOut);
        output.WriteStartArray("responses");
        foreach (ViewResponseRecord r in responses)
        {
            output.WriteStartObject();
            output.WriteNumber("sequence", r.Sequence);
            output.WriteString("response_id", r.ResponseId);
            output.WriteString("event", r.Event);
            output.WriteString("submitted_at_utc", r.SubmittedAtUtc.ToString("O", System.Globalization.CultureInfo.InvariantCulture));
            output.WritePropertyName("payload");
            using JsonDocument payloadDoc = JsonDocument.Parse(r.PayloadJson);
            payloadDoc.RootElement.WriteTo(output);
            output.WriteEndObject();
        }

        output.WriteEndArray();
        output.WriteEndObject();
    }

    /// <summary>Returns active session views ordered newest-first.</summary>
    public IReadOnlyList<RegisteredViewInfo> ListViews(int maxCount = 25)
    {
        return entries.Values
            .OrderByDescending(v => v.Order)
            .Take(Math.Max(1, maxCount))
            .Select(v => new RegisteredViewInfo(
                v.Token,
                v.Title,
                RoutePrefix + v.Token + "/" + Uri.EscapeDataString(v.EntryFile),
                v.SavedPath,
                v.ProbeEnabled,
                v.CreatedAtUtc))
            .ToList();
    }

    public HttpResponse Handle(HttpRequest request, Func<int, string, string, HttpResponse> error) =>
        HandleAsync(request, error, CancellationToken.None).GetAwaiter().GetResult();

    public async Task<HttpResponse> HandleAsync(
        HttpRequest request,
        Func<int, string, string, HttpResponse> error,
        CancellationToken cancellation)
    {
        HttpResponse response = await HandleCoreAsync(request, error, cancellation).ConfigureAwait(false);
        ApplySecurityHeaders(response);
        return response;
    }

    private static void ApplySecurityHeaders(HttpResponse response)
    {
        response.ExtraHeaders["Content-Security-Policy"] = ViewContentSecurityPolicy;
        response.ExtraHeaders["X-Frame-Options"] = "DENY";
    }

    private async Task<HttpResponse> HandleCoreAsync(
        HttpRequest request,
        Func<int, string, string, HttpResponse> error,
        CancellationToken cancellation)
    {
        string pathOnly = StripQuery(request.Path);
        string rest = pathOnly.Substring(RoutePrefix.Length);
        int slash = rest.IndexOf('/');
        string token = slash < 0 ? rest : rest.Substring(0, slash);
        string relative = slash < 0 ? string.Empty : rest.Substring(slash + 1);

        if (token.Length == 0 || !entries.TryGetValue(token, out ViewEntry? entry))
        {
            return error(404, "view_not_found", "No registered WebView report exists for this token.");
        }

        // Live CSRF-proof cross-probe endpoint: POST /views/<token>/probe
        if (string.Equals(relative, "probe", StringComparison.Ordinal))
        {
            return await HandleProbeAsync(entry, request, error, cancellation).ConfigureAwait(false);
        }

        // Interactive form / GUI / drawing canvas callback: POST /views/<token>/submit
        if (string.Equals(relative, "submit", StringComparison.Ordinal))
        {
            return HandleSubmit(entry, request, error);
        }

        if (!string.Equals(request.Method, "GET", StringComparison.Ordinal) &&
            !string.Equals(request.Method, "HEAD", StringComparison.Ordinal))
        {
            HttpResponse refused = error(405, "method_not_allowed", request.Path + " accepts GET or HEAD only.");
            refused.ExtraHeaders["Allow"] = "GET, HEAD";
            return refused;
        }

        if (entry.InlineHtmlBytes is not null)
        {
            if (relative.Length == 0 || string.Equals(relative, "index.html", StringComparison.OrdinalIgnoreCase))
            {
                byte[] payload = InjectProbeBootstrap(entry.InlineHtmlBytes, entry);
                return string.Equals(request.Method, "HEAD", StringComparison.Ordinal)
                    ? new HttpResponse(200, Array.Empty<byte>(), "text/html; charset=utf-8")
                    : new HttpResponse(200, payload, "text/html; charset=utf-8");
            }

            if (entry.ExtraAssets is not null && entry.ExtraAssets.TryGetValue(relative, out byte[]? assetBytes))
            {
                string contentType = GuessAssetContentType(relative);
                return string.Equals(request.Method, "HEAD", StringComparison.Ordinal)
                    ? new HttpResponse(200, Array.Empty<byte>(), contentType)
                    : new HttpResponse(200, assetBytes, contentType);
            }

            return error(404, "not_found", "Inline WebView report has no asset at " + pathOnly + ".");
        }

        if (relative.Length == 0)
        {
            var redirect = new HttpResponse(302, Array.Empty<byte>(), "text/plain; charset=utf-8");
            redirect.ExtraHeaders["Location"] = RoutePrefix + token + "/" + Uri.EscapeDataString(entry.EntryFile);
            return redirect;
        }

        HttpResponse fileResponse = StaticDocsHandler.ServeRelativeFile(request.Method, entry.Directory, relative, pathOnly, error);
        if (fileResponse.Status == 200 &&
            entry.ProbeEnabled &&
            entry.ProbeNonce is not null &&
            fileResponse.ContentType.StartsWith("text/html", StringComparison.OrdinalIgnoreCase) &&
            !string.Equals(request.Method, "HEAD", StringComparison.Ordinal))
        {
            byte[] injected = InjectProbeBootstrap(fileResponse.Body, entry);
            return new HttpResponse(200, injected, fileResponse.ContentType);
        }

        return fileResponse;
    }

    private async Task<HttpResponse> HandleProbeAsync(
        ViewEntry entry,
        HttpRequest request,
        Func<int, string, string, HttpResponse> error,
        CancellationToken cancellation)
    {
        if (!string.Equals(request.Method, "POST", StringComparison.Ordinal))
        {
            HttpResponse wrong = error(405, "method_not_allowed", request.Path + " accepts POST only.");
            wrong.ExtraHeaders["Allow"] = "POST";
            return wrong;
        }

        if (!entry.ProbeEnabled || string.IsNullOrEmpty(entry.ProbeNonce))
        {
            return error(403, "probe_disabled", "Live cross-probing is not enabled for this WebView.");
        }

        string? suppliedNonce = request.Header(NonceHeader);
        if (string.IsNullOrEmpty(suppliedNonce) || !FixedTimeEquals(suppliedNonce, entry.ProbeNonce))
        {
            return error(403, "invalid_probe_nonce", "Missing or invalid X-View-Nonce header.");
        }

        ViewProbeRequest probeReq;
        try
        {
            using JsonDocument doc = JsonDocument.Parse(request.Body.Length == 0 ? "{}"u8.ToArray() : request.Body);
            JsonElement root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
            {
                return error(400, "invalid_input", "Probe payload must be a JSON object.");
            }

            string action = root.TryGetProperty("action", out JsonElement aEl) && aEl.ValueKind == JsonValueKind.String
                ? (aEl.GetString() ?? string.Empty).Trim()
                : string.Empty;
            if (!AllowedProbeActions.Contains(action))
            {
                return error(403, "forbidden_probe_action", "Cross-probe action is not allowlisted: " + action);
            }

            string documentPath = root.TryGetProperty("document_path", out JsonElement dEl) && dEl.ValueKind == JsonValueKind.String
                ? (dEl.GetString() ?? string.Empty).Trim()
                : string.Empty;
            if (documentPath.Length == 0 &&
                root.TryGetProperty("library_path", out JsonElement libEl) && libEl.ValueKind == JsonValueKind.String)
            {
                documentPath = (libEl.GetString() ?? string.Empty).Trim();
            }

            bool docOptional = action is "show_designator" or "show_designators" or "show_pin" or "show_net" or "focus_project";
            if (!docOptional && documentPath.Length == 0)
            {
                return error(400, "invalid_input", "document_path is required for cross-probing.");
            }

            var ids = new List<string>();
            if (root.TryGetProperty("object_ids", out JsonElement idsEl) && idsEl.ValueKind == JsonValueKind.Array)
            {
                foreach (JsonElement idItem in idsEl.EnumerateArray())
                {
                    if (idItem.ValueKind == JsonValueKind.String)
                    {
                        string? s = idItem.GetString();
                        if (!string.IsNullOrWhiteSpace(s))
                        {
                            ids.Add(s.Trim());
                        }
                    }
                }
            }

            string? netName = root.TryGetProperty("net_name", out JsonElement nEl) && nEl.ValueKind == JsonValueKind.String
                ? nEl.GetString()?.Trim()
                : null;
            string? violationId = root.TryGetProperty("violation_id", out JsonElement vEl) && vEl.ValueKind == JsonValueKind.String
                ? vEl.GetString()?.Trim()
                : null;
            string? designator = root.TryGetProperty("designator", out JsonElement desEl) && desEl.ValueKind == JsonValueKind.String
                ? desEl.GetString()?.Trim()
                : null;

            List<string>? designators = null;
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

            string? pin = root.TryGetProperty("pin", out JsonElement pinEl) && pinEl.ValueKind == JsonValueKind.String
                ? pinEl.GetString()?.Trim()
                : null;
            string? targetKind = null;
            if (root.TryGetProperty("target_kind", out JsonElement kindEl) && kindEl.ValueKind == JsonValueKind.String)
            {
                string? k = kindEl.GetString()?.Trim().ToLowerInvariant();
                if (k is "sch" or "pcb")
                {
                    targetKind = k;
                }
            }

            string? projectPath = root.TryGetProperty("project_path", out JsonElement projEl) && projEl.ValueKind == JsonValueKind.String
                ? projEl.GetString()?.Trim()
                : null;
            string? libraryItem = root.TryGetProperty("library_item", out JsonElement libItemEl) && libItemEl.ValueKind == JsonValueKind.String
                ? libItemEl.GetString()?.Trim()
                : null;
            bool? libraryIsSymbol = root.TryGetProperty("library_is_symbol", out JsonElement libSymEl) &&
                (libSymEl.ValueKind == JsonValueKind.True || libSymEl.ValueKind == JsonValueKind.False)
                ? libSymEl.GetBoolean()
                : null;

            probeReq = new ViewProbeRequest(
                action,
                documentPath,
                ids,
                netName,
                violationId,
                designator,
                designators,
                pin,
                targetKind,
                projectPath,
                libraryItem,
                libraryIsSymbol);
        }
        catch (JsonException ex)
        {
            return error(400, "invalid_json", "Invalid cross-probe JSON: " + ex.Message);
        }

        if (probeHandler is null)
        {
            return error(503, "probe_unavailable", "Live cross-probing handler is not connected in this host.");
        }

        ViewProbeResult result = await probeHandler(probeReq, cancellation).ConfigureAwait(false);
        byte[] body = JsonSerializer.SerializeToUtf8Bytes(new
        {
            ok = result.Ok,
            code = result.Code,
            message = result.Message,
        });
        return new HttpResponse(result.Status, body, "application/json; charset=utf-8");
    }

    private static HttpResponse HandleSubmit(
        ViewEntry entry,
        HttpRequest request,
        Func<int, string, string, HttpResponse> error)
    {
        if (!string.Equals(request.Method, "POST", StringComparison.Ordinal))
        {
            HttpResponse wrong = error(405, "method_not_allowed", request.Path + " accepts POST only.");
            wrong.ExtraHeaders["Allow"] = "POST";
            return wrong;
        }

        if (!entry.ProbeEnabled || string.IsNullOrEmpty(entry.ProbeNonce))
        {
            return error(403, "submit_disabled", "Interactive WebView submission is not enabled for this view.");
        }

        string? suppliedNonce = request.Header(NonceHeader);
        if (string.IsNullOrEmpty(suppliedNonce) || !FixedTimeEquals(suppliedNonce, entry.ProbeNonce))
        {
            return error(403, "invalid_view_nonce", "Missing or invalid X-View-Nonce header.");
        }

        if (request.Body.Length > MaxSubmitBodyBytes)
        {
            return error(413, "payload_too_large", "Submitted WebView payload exceeds 512 KiB limit.");
        }

        string eventName = "submit";
        string payloadJson;
        try
        {
            using JsonDocument doc = JsonDocument.Parse(request.Body.Length == 0 ? "{}"u8.ToArray() : request.Body);
            JsonElement root = doc.RootElement;
            if (root.ValueKind == JsonValueKind.Object && root.TryGetProperty("payload", out JsonElement pEl))
            {
                if (root.TryGetProperty("event", out JsonElement evEl) && evEl.ValueKind == JsonValueKind.String && !string.IsNullOrWhiteSpace(evEl.GetString()))
                {
                    eventName = evEl.GetString()!.Trim();
                }

                payloadJson = pEl.GetRawText();
            }
            else
            {
                payloadJson = root.GetRawText();
            }
        }
        catch (JsonException ex)
        {
            return error(400, "invalid_json", "Invalid WebView submission JSON: " + ex.Message);
        }

        ViewResponseRecord record = entry.Mailbox.Add(eventName, payloadJson);
        byte[] body = JsonSerializer.SerializeToUtf8Bytes(new
        {
            ok = true,
            sequence = record.Sequence,
            response_id = record.ResponseId,
            @event = record.Event,
            submitted_at_utc = record.SubmittedAtUtc.ToString("O", System.Globalization.CultureInfo.InvariantCulture),
        });
        return new HttpResponse(200, body, "application/json; charset=utf-8");
    }

    private static byte[] InjectProbeBootstrap(byte[] htmlBytes, ViewEntry entry)
    {
        if (!entry.ProbeEnabled || string.IsNullOrEmpty(entry.ProbeNonce))
        {
            return htmlBytes;
        }

        string html = Encoding.UTF8.GetString(htmlBytes);
        string probeUrl = RoutePrefix + entry.Token + "/probe";
        string submitUrl = RoutePrefix + entry.Token + "/submit";
        string cfgJson = JsonSerializer.Serialize(new
        {
            token = entry.Token,
            url = probeUrl,
            submitUrl,
            nonce = entry.ProbeNonce,
        });
        string script =
            "<script>window.__AGENT_MONKEY_PROBE__=" + cfgJson + ";(function(){var c=window.__AGENT_MONKEY_PROBE__;" +
            "window.agentMonkey={token:c.token,probeUrl:c.url,submitUrl:c.submitUrl," +
            "probe:function(req){return fetch(c.url,{method:'POST',headers:{'Content-Type':'application/json','X-View-Nonce':c.nonce},body:JSON.stringify(req||{})}).then(function(r){return r.json();});}," +
            "submit:function(payload,eventName){return fetch(c.submitUrl,{method:'POST',headers:{'Content-Type':'application/json','X-View-Nonce':c.nonce},body:JSON.stringify({event:eventName||'submit',payload:payload===undefined?null:payload})}).then(function(r){return r.json();});}" +
            "};})();</script>";

        int markerIdx = html.IndexOf(ReportRenderer.ProbeBootstrapMarker, StringComparison.Ordinal);
        if (markerIdx >= 0)
        {
            html = html.Substring(0, markerIdx) + script + html.Substring(markerIdx + ReportRenderer.ProbeBootstrapMarker.Length);
            return Encoding.UTF8.GetBytes(html);
        }

        int bodyEnd = html.LastIndexOf("</body>", StringComparison.OrdinalIgnoreCase);
        if (bodyEnd >= 0)
        {
            html = html.Substring(0, bodyEnd) + script + html.Substring(bodyEnd);
            return Encoding.UTF8.GetBytes(html);
        }

        int htmlEnd = html.LastIndexOf("</html>", StringComparison.OrdinalIgnoreCase);
        if (htmlEnd >= 0)
        {
            html = html.Substring(0, htmlEnd) + script + html.Substring(htmlEnd);
            return Encoding.UTF8.GetBytes(html);
        }

        return Encoding.UTF8.GetBytes(html + script);
    }

    private static string GuessAssetContentType(string relativePath)
    {
        return Path.GetExtension(relativePath).ToLowerInvariant() switch
        {
            ".png" => "image/png",
            ".jpg" or ".jpeg" => "image/jpeg",
            ".svg" => "image/svg+xml",
            ".webp" => "image/webp",
            ".gif" => "image/gif",
            ".css" => "text/css; charset=utf-8",
            ".js" => "application/javascript; charset=utf-8",
            _ => "application/octet-stream",
        };
    }

    private static bool FixedTimeEquals(string a, string b)
    {
        byte[] aBytes = Encoding.UTF8.GetBytes(a);
        byte[] bBytes = Encoding.UTF8.GetBytes(b);
        return aBytes.Length == bBytes.Length && CryptographicOperations.FixedTimeEquals(aBytes, bBytes);
    }

    private static string NewToken()
    {
        byte[] bytes = new byte[12];
        RandomNumberGenerator.Fill(bytes);
        return Convert.ToHexString(bytes).ToLowerInvariant();
    }

    private static string NewNonce()
    {
        byte[] bytes = new byte[16];
        RandomNumberGenerator.Fill(bytes);
        return Convert.ToHexString(bytes).ToLowerInvariant();
    }

    private static string StripQuery(string target)
    {
        int q = target.IndexOf('?');
        return q < 0 ? target : target.Substring(0, q);
    }
}
