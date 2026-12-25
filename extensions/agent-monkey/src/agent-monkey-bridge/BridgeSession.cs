using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace AgentMonkey.Bridge;

/// <summary>
/// Reads newline-delimited JSON-RPC 2.0 messages from <c>stdin</c>, forwards each
/// to Agent Monkey's loopback <c>/mcp</c> HTTP endpoint with the per-user Bearer token,
/// transparently retries once after re-reading the token file on <c>401</c>, and writes
/// single-line JSON-RPC responses to <c>stdout</c>.
/// </summary>
internal sealed class BridgeSession
{
    public const int AltiumNotRunningErrorCode = -32001;
    public const int UnauthorizedErrorCode = -32002;
    public const int BridgeHttpErrorCode = -32000;
    public const int MinimumTokenLength = 32;

    private const string MetaPrefix = "io.modelcontextprotocol/";

    private readonly BridgeOptions options;
    private readonly HttpClient httpClient;
    private readonly TextReader input;
    private readonly TextWriter output;
    private readonly TextWriter error;
    private readonly string instancesDirectory;
    private readonly Func<int, bool> isProcessAlive;
    private string? cachedToken;
    private string? negotiatedProtocolVersion;

    public BridgeSession(
        BridgeOptions options,
        HttpClient httpClient,
        TextReader input,
        TextWriter output,
        TextWriter error,
        string? instancesDirectory = null,
        Func<int, bool>? isProcessAlive = null)
    {
        this.options = options;
        this.httpClient = httpClient;
        this.input = input;
        this.output = output;
        this.error = error;
        this.instancesDirectory = string.IsNullOrWhiteSpace(instancesDirectory)
            ? DefaultInstancesDirectory()
            : instancesDirectory!;
        this.isProcessAlive = isProcessAlive ?? DefaultIsProcessAlive;
    }

    public static string DefaultInstancesDirectory() =>
        Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "AgentMonkey",
            "instances");

    public static HttpClient CreateDefaultHttpClient()
    {
        var handler = new SocketsHttpHandler
        {
            UseProxy = false,
            AutomaticDecompression = DecompressionMethods.None,
            ConnectTimeout = TimeSpan.FromSeconds(5),
        };
        return new HttpClient(handler, disposeHandler: true)
        {
            // Slightly above Agent Monkey's 180s server handler timeout so long CAD ops complete cleanly.
            Timeout = TimeSpan.FromSeconds(210),
        };
    }

    public static string? ReadTokenFile(string path)
    {
        try
        {
            string token = File.ReadAllText(path, Encoding.ASCII).Trim();
            return token.Length < MinimumTokenLength ? null : token;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            return null;
        }
    }

    public async Task<int> RunAsync(CancellationToken cancellation)
    {
        cachedToken = ReadTokenFile(options.TokenFilePath);

        while (!cancellation.IsCancellationRequested)
        {
            string? line;
            try
            {
#if NET7_0_OR_GREATER
                line = await input.ReadLineAsync(cancellation).ConfigureAwait(false);
#else
                line = await input.ReadLineAsync().ConfigureAwait(false);
#endif
            }
            catch (OperationCanceledException)
            {
                break;
            }

            if (line is null)
            {
                break;
            }

            string trimmed = line.Trim().TrimStart('\uFEFF');
            if (trimmed.Length == 0)
            {
                continue;
            }

            await ProcessLineAsync(trimmed, cancellation).ConfigureAwait(false);
        }

        return 0;
    }

    private async Task ProcessLineAsync(string line, CancellationToken cancellation)
    {
        RequestMetadata meta = InspectRequest(line);

        // If we had no token on startup (e.g., created later), try reading before sending.
        if (cachedToken is null)
        {
            cachedToken = ReadTokenFile(options.TokenFilePath);
        }

        HttpResponseMessage? response = null;
        try
        {
            response = await SendOnceAsync(line, meta, cachedToken, cancellation).ConfigureAwait(false);
            if (response.StatusCode == HttpStatusCode.Unauthorized)
            {
                string? refreshed = ReadTokenFile(options.TokenFilePath);
                if (!string.IsNullOrEmpty(refreshed))
                {
                    cachedToken = refreshed;
                    response.Dispose();
                    response = await SendOnceAsync(line, meta, cachedToken, cancellation).ConfigureAwait(false);
                }
            }

            await HandleHttpResponseAsync(response, meta, cancellation).ConfigureAwait(false);
        }
        catch (HttpRequestException ex)
        {
            IReadOnlyList<int> otherPorts = DiscoverActiveInstancePorts(instancesDirectory, options.Port, isProcessAlive);
            string clue = FormatActiveInstancesClue(otherPorts);
            await error.WriteLineAsync(
                "agent-monkey-bridge: connection failed to " + options.EndpointUri + ": " + ex.Message +
                (clue.Length > 0 ? " " + clue : string.Empty)).ConfigureAwait(false);
            if (meta.HasId)
            {
                string msg = clue.Length > 0
                    ? "Altium Designer (Agent Monkey) is not running on " + options.HostAndPort + ". " + clue
                    : "Altium Designer (Agent Monkey) is not running on " + options.HostAndPort + ". Start Altium Designer and retry.";
                await WriteJsonRpcErrorAsync(meta.IdRawJson!, AltiumNotRunningErrorCode, msg).ConfigureAwait(false);
            }
        }
        catch (TaskCanceledException) when (!cancellation.IsCancellationRequested)
        {
            await error.WriteLineAsync("agent-monkey-bridge: request timed out waiting for " + options.EndpointUri + ".").ConfigureAwait(false);
            if (meta.HasId)
            {
                string msg = "Timed out waiting for Altium Designer (Agent Monkey) on " + options.HostAndPort + ".";
                await WriteJsonRpcErrorAsync(meta.IdRawJson!, AltiumNotRunningErrorCode, msg).ConfigureAwait(false);
            }
        }
        finally
        {
            response?.Dispose();
        }
    }

    private async Task<HttpResponseMessage> SendOnceAsync(
        string jsonLine,
        RequestMetadata meta,
        string? token,
        CancellationToken cancellation)
    {
        using var request = new HttpRequestMessage(HttpMethod.Post, options.EndpointUri)
        {
            Content = new ByteArrayContent(Encoding.UTF8.GetBytes(jsonLine)),
        };
        request.Content.Headers.ContentType = new MediaTypeHeaderValue("application/json")
        {
            CharSet = "utf-8",
        };
        request.Headers.Accept.Add(new MediaTypeWithQualityHeaderValue("application/json"));
        request.Headers.Accept.Add(new MediaTypeWithQualityHeaderValue("text/event-stream"));

        if (!string.IsNullOrEmpty(token))
        {
            request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
        }

        string? protocolVersion = meta.MetaProtocolVersion ?? negotiatedProtocolVersion;
        if (!string.IsNullOrEmpty(protocolVersion) && !string.Equals(meta.Method, "initialize", StringComparison.Ordinal))
        {
            request.Headers.TryAddWithoutValidation("MCP-Protocol-Version", protocolVersion);
        }

        // Support 2026-07-28 header-mirrored requests if a client sends params._meta.io.modelcontextprotocol/protocolVersion.
        if (!string.IsNullOrEmpty(meta.MetaProtocolVersion) && !string.IsNullOrEmpty(meta.Method))
        {
            request.Headers.TryAddWithoutValidation("Mcp-Method", meta.Method);
            if (string.Equals(meta.Method, "tools/call", StringComparison.Ordinal) && !string.IsNullOrEmpty(meta.ToolName))
            {
                request.Headers.TryAddWithoutValidation("Mcp-Name", EncodeHeaderValue(meta.ToolName));
            }
        }

        return await httpClient.SendAsync(request, HttpCompletionOption.ResponseContentRead, cancellation).ConfigureAwait(false);
    }

    private async Task HandleHttpResponseAsync(
        HttpResponseMessage response,
        RequestMetadata meta,
        CancellationToken cancellation)
    {
        if (response.StatusCode == HttpStatusCode.Accepted || response.StatusCode == HttpStatusCode.NoContent)
        {
            return;
        }

#if NET6_0_OR_GREATER
        string body = await response.Content.ReadAsStringAsync(cancellation).ConfigureAwait(false);
#else
        string body = await response.Content.ReadAsStringAsync().ConfigureAwait(false);
#endif
        string mediaType = response.Content.Headers.ContentType?.MediaType ?? string.Empty;

        if (response.StatusCode == HttpStatusCode.OK)
        {
            if (string.IsNullOrWhiteSpace(body))
            {
                return;
            }

            if (string.Equals(mediaType, "text/event-stream", StringComparison.OrdinalIgnoreCase))
            {
                foreach (string ssePayload in ParseSsePayloads(body))
                {
                    CaptureNegotiatedProtocolVersion(meta, ssePayload);
                    await WriteSingleLineJsonAsync(ssePayload).ConfigureAwait(false);
                }

                return;
            }

            CaptureNegotiatedProtocolVersion(meta, body);
            await WriteSingleLineJsonAsync(body).ConfigureAwait(false);
            return;
        }

        // Non-2xx status: if the server already returned a valid JSON-RPC envelope (e.g. 400 parse/header error), forward it.
        if (meta.HasId && IsJsonRpcEnvelope(body))
        {
            await WriteSingleLineJsonAsync(body).ConfigureAwait(false);
            return;
        }

        int statusCode = (int)response.StatusCode;
        await error.WriteLineAsync("agent-monkey-bridge: HTTP " + statusCode.ToString(CultureInfo.InvariantCulture) + " from " + options.EndpointUri + ".").ConfigureAwait(false);

        if (!meta.HasId)
        {
            return;
        }

        if (response.StatusCode == HttpStatusCode.Unauthorized)
        {
            string message = "Unauthorized connecting to Agent Monkey on " + options.HostAndPort +
                ". Verify the token file at " + options.TokenFilePath + " or run install.ps1.";
            await WriteJsonRpcErrorAsync(meta.IdRawJson!, UnauthorizedErrorCode, message).ConfigureAwait(false);
            return;
        }

        string detail = ExtractErrorMessage(body);
        string fallbackMessage = string.IsNullOrEmpty(detail)
            ? "Agent Monkey returned HTTP " + statusCode.ToString(CultureInfo.InvariantCulture) + " from " + options.HostAndPort + "."
            : "Agent Monkey HTTP " + statusCode.ToString(CultureInfo.InvariantCulture) + ": " + detail;
        await WriteJsonRpcErrorAsync(meta.IdRawJson!, BridgeHttpErrorCode, fallbackMessage).ConfigureAwait(false);
    }

    private void CaptureNegotiatedProtocolVersion(RequestMetadata meta, string responseJson)
    {
        if (!string.Equals(meta.Method, "initialize", StringComparison.Ordinal))
        {
            return;
        }

        try
        {
            using JsonDocument doc = JsonDocument.Parse(responseJson);
            if (doc.RootElement.ValueKind == JsonValueKind.Object &&
                doc.RootElement.TryGetProperty("result", out JsonElement result) &&
                result.ValueKind == JsonValueKind.Object &&
                result.TryGetProperty("protocolVersion", out JsonElement version) &&
                version.ValueKind == JsonValueKind.String)
            {
                string? negotiated = version.GetString();
                if (!string.IsNullOrWhiteSpace(negotiated))
                {
                    negotiatedProtocolVersion = negotiated;
                }
            }
        }
        catch (JsonException)
        {
            // Ignore malformed responses; they are forwarded as-is.
        }
    }

    private async Task WriteSingleLineJsonAsync(string json)
    {
        string singleLine = CompactToSingleLine(json);
        if (singleLine.Length == 0)
        {
            return;
        }

        await output.WriteLineAsync(singleLine).ConfigureAwait(false);
        await output.FlushAsync().ConfigureAwait(false);
    }

    private async Task WriteJsonRpcErrorAsync(string idRawJson, int code, string message)
    {
        using var stream = new MemoryStream();
        using (var writer = new Utf8JsonWriter(stream))
        {
            writer.WriteStartObject();
            writer.WriteString("jsonrpc", "2.0");
            writer.WritePropertyName("id");
            writer.WriteRawValue(idRawJson, skipInputValidation: true);
            writer.WriteStartObject("error");
            writer.WriteNumber("code", code);
            writer.WriteString("message", message);
            writer.WriteEndObject();
            writer.WriteEndObject();
        }

        string payload = Encoding.UTF8.GetString(stream.ToArray());
        await output.WriteLineAsync(payload).ConfigureAwait(false);
        await output.FlushAsync().ConfigureAwait(false);
    }

    internal static IEnumerable<string> ParseSsePayloads(string sseBody)
    {
        var results = new List<string>();
        var currentData = new StringBuilder();
        using var reader = new StringReader(sseBody);
        string? line;
        while ((line = reader.ReadLine()) is not null)
        {
            if (line.Length == 0)
            {
                FlushEvent(currentData, results);
                continue;
            }

            if (line.StartsWith("data:", StringComparison.Ordinal))
            {
                string data = line.Length > 5 && line[5] == ' ' ? line.Substring(6) : line.Substring(5);
                if (currentData.Length > 0)
                {
                    currentData.Append('\n');
                }

                currentData.Append(data);
            }
        }

        FlushEvent(currentData, results);
        return results;
    }

    private static void FlushEvent(StringBuilder currentData, List<string> results)
    {
        if (currentData.Length == 0)
        {
            return;
        }

        string payload = currentData.ToString().Trim();
        currentData.Clear();
        if (payload.Length > 0 && !string.Equals(payload, "[DONE]", StringComparison.Ordinal))
        {
            results.Add(payload);
        }
    }

    private static string CompactToSingleLine(string raw)
    {
        string trimmed = raw.Trim();
        if (trimmed.Length == 0)
        {
            return string.Empty;
        }

        if (trimmed.IndexOf('\n') < 0 && trimmed.IndexOf('\r') < 0)
        {
            return trimmed;
        }

        try
        {
            using JsonDocument doc = JsonDocument.Parse(trimmed);
            using var stream = new MemoryStream();
            using (var writer = new Utf8JsonWriter(stream))
            {
                doc.RootElement.WriteTo(writer);
            }

            return Encoding.UTF8.GetString(stream.ToArray());
        }
        catch (JsonException)
        {
            return trimmed.Replace("\r", string.Empty, StringComparison.Ordinal).Replace("\n", " ", StringComparison.Ordinal);
        }
    }

    private static bool IsJsonRpcEnvelope(string body)
    {
        if (string.IsNullOrWhiteSpace(body))
        {
            return false;
        }

        try
        {
            using JsonDocument doc = JsonDocument.Parse(body);
            JsonElement root = doc.RootElement;
            return root.ValueKind == JsonValueKind.Object &&
                root.TryGetProperty("jsonrpc", out JsonElement v) &&
                v.ValueKind == JsonValueKind.String &&
                string.Equals(v.GetString(), "2.0", StringComparison.Ordinal) &&
                (root.TryGetProperty("result", out _) || root.TryGetProperty("error", out _));
        }
        catch (JsonException)
        {
            return false;
        }
    }

    private static string ExtractErrorMessage(string body)
    {
        if (string.IsNullOrWhiteSpace(body))
        {
            return string.Empty;
        }

        try
        {
            using JsonDocument doc = JsonDocument.Parse(body);
            if (doc.RootElement.ValueKind == JsonValueKind.Object &&
                doc.RootElement.TryGetProperty("message", out JsonElement msg) &&
                msg.ValueKind == JsonValueKind.String)
            {
                return msg.GetString() ?? string.Empty;
            }
        }
        catch (JsonException)
        {
            // Fall through to plain-text snippet.
        }

        string collapsed = body.Trim().Replace("\r", string.Empty, StringComparison.Ordinal).Replace("\n", " ", StringComparison.Ordinal);
        return collapsed.Length > 200 ? collapsed.Substring(0, 200) : collapsed;
    }

    private static string EncodeHeaderValue(string value)
    {
        foreach (char c in value)
        {
            if (c < 0x20 || c > 0x7E)
            {
                return "=?base64?" + Convert.ToBase64String(Encoding.UTF8.GetBytes(value)) + "?=";
            }
        }

        return value;
    }

    private static RequestMetadata InspectRequest(string line)
    {
        try
        {
            using JsonDocument doc = JsonDocument.Parse(line);
            JsonElement root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object)
            {
                return default;
            }

            string? idRaw = null;
            if (root.TryGetProperty("id", out JsonElement idElement) &&
                (idElement.ValueKind == JsonValueKind.String || idElement.ValueKind == JsonValueKind.Number))
            {
                idRaw = idElement.GetRawText();
            }

            string? method = root.TryGetProperty("method", out JsonElement methodElement) &&
                methodElement.ValueKind == JsonValueKind.String
                ? methodElement.GetString()
                : null;

            string? metaProtocolVersion = null;
            string? toolName = null;
            if (root.TryGetProperty("params", out JsonElement paramsElement) &&
                paramsElement.ValueKind == JsonValueKind.Object)
            {
                if (paramsElement.TryGetProperty("_meta", out JsonElement metaElement) &&
                    metaElement.ValueKind == JsonValueKind.Object &&
                    metaElement.TryGetProperty(MetaPrefix + "protocolVersion", out JsonElement versionEl) &&
                    versionEl.ValueKind == JsonValueKind.String)
                {
                    metaProtocolVersion = versionEl.GetString();
                }

                if (paramsElement.TryGetProperty("name", out JsonElement nameEl) &&
                    nameEl.ValueKind == JsonValueKind.String)
                {
                    toolName = nameEl.GetString();
                }
            }

            return new RequestMetadata(idRaw, method, metaProtocolVersion, toolName);
        }
        catch (JsonException)
        {
            return default;
        }
    }

    internal static string FormatActiveInstancesClue(IReadOnlyList<int> activeOtherPorts)
    {
        if (activeOtherPorts is null || activeOtherPorts.Count == 0)
        {
            return string.Empty;
        }

        var portStrings = new string[activeOtherPorts.Count];
        for (int i = 0; i < activeOtherPorts.Count; i++)
        {
            portStrings[i] = activeOtherPorts[i].ToString(CultureInfo.InvariantCulture);
        }

        string first = portStrings[0];
        return "Active Altium instance(s) detected on port(s): " + string.Join(", ", portStrings) +
            " \u2014 set AGENT_MONKEY_PORT=" + first + " or pass --port " + first + ".";
    }

    internal static IReadOnlyList<int> DiscoverActiveInstancePorts(
        string instancesDir,
        int excludePort,
        Func<int, bool>? isAlive = null)
    {
        if (string.IsNullOrWhiteSpace(instancesDir) || !Directory.Exists(instancesDir))
        {
            return Array.Empty<int>();
        }

        Func<int, bool> checkAlive = isAlive ?? DefaultIsProcessAlive;
        var ports = new SortedSet<int>();
        string[] files;
        try
        {
            files = Directory.GetFiles(instancesDir, "*.json");
        }
        catch
        {
            return Array.Empty<int>();
        }

        foreach (string file in files)
        {
            int pid = 0;
            int port = 0;
            bool valid = false;
            try
            {
                byte[] bytes = File.ReadAllBytes(file);
                using JsonDocument doc = JsonDocument.Parse(bytes);
                JsonElement root = doc.RootElement;
                if (root.ValueKind == JsonValueKind.Object &&
                    root.TryGetProperty("pid", out JsonElement pidEl) && pidEl.TryGetInt32(out pid) && pid > 0 &&
                    root.TryGetProperty("port", out JsonElement portEl) && portEl.TryGetInt32(out port) &&
                    port >= BridgeOptions.MinimumPort && port <= BridgeOptions.MaximumPort)
                {
                    valid = true;
                }
            }
            catch
            {
                valid = false;
            }

            bool alive = false;
            if (valid)
            {
                try
                {
                    alive = checkAlive(pid);
                }
                catch
                {
                    alive = false;
                }
            }

            if (!valid || !alive)
            {
                try
                {
                    File.Delete(file);
                }
                catch
                {
                }

                continue;
            }

            if (port != excludePort)
            {
                ports.Add(port);
            }
        }

        if (ports.Count == 0)
        {
            return Array.Empty<int>();
        }

        var result = new List<int>(ports.Count);
        foreach (int p in ports)
        {
            result.Add(p);
        }

        return result;
    }

    private static bool DefaultIsProcessAlive(int pid)
    {
        if (pid <= 0)
        {
            return false;
        }

        try
        {
            using Process process = Process.GetProcessById(pid);
            return !process.HasExited;
        }
        catch (ArgumentException)
        {
            return false;
        }
        catch (InvalidOperationException)
        {
            return false;
        }
        catch (Win32Exception)
        {
            return true;
        }
    }

    private readonly struct RequestMetadata
    {
        public RequestMetadata(string? idRawJson, string? method, string? metaProtocolVersion, string? toolName)
        {
            IdRawJson = idRawJson;
            Method = method;
            MetaProtocolVersion = metaProtocolVersion;
            ToolName = toolName;
        }

        public string? IdRawJson { get; }

        public bool HasId => IdRawJson is not null;

        public string? Method { get; }

        public string? MetaProtocolVersion { get; }

        public string? ToolName { get; }
    }
}
