using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using AgentMonkey.Core.Generated;
using AgentMonkey.Core.Http;
using AgentMonkey.Core.Json;
using AgentMonkey.Core.Operations;

namespace AgentMonkey.Core.Mcp;

/// <summary>
/// The part of MCP Streamable HTTP that Agent Monkey needs, over the generated
/// tool list. Every request is answered with one JSON object; there are no
/// sessions, streams or server notifications. The caller has already checked
/// the method, Host, Origin and token.
/// <list type="bullet">
/// <item>Protocol 2026-07-28: <c>server/discover</c>, <c>tools/list</c> and
/// <c>tools/call</c>, each carrying its version in <c>_meta</c> and headers.</item>
/// <item>The initialization-based versions in <see cref="LegacyVersions"/>, for
/// clients that do not speak 2026-07-28 yet: <c>initialize</c>, then
/// <c>tools/list</c>, <c>tools/call</c> and <c>ping</c> with the negotiated
/// version in the <c>MCP-Protocol-Version</c> header. No session is issued.</item>
/// </list>
/// </summary>
public sealed class McpEndpoint
{
    public const string Path = "/mcp";
    public const string ProtocolVersion = "2026-07-28";

    /// <summary>Initialization-based versions also served, newest first. Codex 0.167 sends 2025-06-18; older Streamable HTTP clients send 2025-03-26.</summary>
    public static readonly IReadOnlyList<string> LegacyVersions = new[] { "2025-11-25", "2025-06-18", "2025-03-26" };

    /// <summary>How long clients may reuse a discover or tools/list result.</summary>
    public const int CacheTtlMilliseconds = 300_000;

    public const int ParseError = -32700;
    public const int InvalidRequest = -32600;
    public const int MethodNotFound = -32601;
    public const int InvalidParams = -32602;
    public const int HeaderMismatch = -32020;
    public const int UnsupportedProtocolVersion = -32022;

    private const string MetaPrefix = "io.modelcontextprotocol/";
    private const string Base64Prefix = "=?base64?";
    private const string Base64Suffix = "?=";

    internal const string Instructions =
        "Agent Monkey reads the design open in this Altium session, from Altium's memory, " +
        "including edits the user has not saved. Start with get_session or list_projects; " +
        "the other tools take full paths of projects and documents. Calls run on Altium's UI " +
        "thread one at a time; altium_busy means a dialog is open, so ask the user to close it. " +
        "Sheets and boards are objects: query_objects lists each with an id, a kind and a parent, " +
        "and create_objects, update_objects, delete_objects and show_objects take those ids; " +
        "lengths are in mils unless units says otherwise, board positions from the user origin. " +
        "For PCB stackups and controlled impedance, use get_layer_stack, evaluate_impedance " +
        "(Altium's live Simbeor 2D solver with forward/reverse modes, stackup_overrides, " +
        "standalone custom_stackup, multi-layer batch_sweeps, and .sls export), and " +
        "manage_layer_stack (profiles, stackup edits, exports, and PNG cross-section diagrams). " +
        "Check get_session.companion_tools.x3.available for fast headless saved-file analysis " +
        "(x3 drc, x3 timing, x3 impedance, x3 compile <project.PrjMbd>, and x3 inspect projects|system-nets|mba). " +
        "For Multi-Board projects (.PrjMbd/.MbaDoc), prefer headless x3 before opening heavy " +
        "projects or assemblies in Altium, never auto-open closed .MbaDoc files (3D STEP tessellation " +
        "can lock Altium's UI), and use live tools for unsaved edits, live .MbsDoc ERC/net " +
        "refactoring (get_multiboard_system, refactor_net), or already-open .MbaDoc 3D actions. " +
        "The edit tools change the open design in memory and leave it unsaved for the user to " +
        "save or undo in Altium; each has a dry_run, and each returns a receipt read back from Altium.";

    private static readonly byte[] ToolsArray = LoadToolsArray();

    private readonly ServerIdentity identity;
    private readonly OperationRunner runner;

    public McpEndpoint(ServerIdentity identity, OperationRunner runner)
    {
        this.identity = identity;
        this.runner = runner;
    }

    public async Task<HttpResponse> HandleAsync(HttpRequest request, CancellationToken cancellation)
    {
        try
        {
            StrictJson.Validate(request.Body);
        }
        catch (ContractException invalid)
        {
            return Error(400, default, ParseError, "Parse error: " + invalid.Message);
        }

        using JsonDocument document = JsonDocument.Parse(request.Body);
        JsonElement message = document.RootElement;
        if (message.ValueKind != JsonValueKind.Object)
        {
            return Error(400, default, InvalidRequest, "Send one JSON-RPC request object; batches are not supported.");
        }

        bool hasId = message.TryGetProperty("id", out JsonElement id);
        if (hasId && !IsValidId(id))
        {
            return Error(400, default, InvalidRequest, "The request id must be a string or an integer.");
        }

        if (!message.TryGetProperty("jsonrpc", out JsonElement version) || version.ValueKind != JsonValueKind.String || version.GetString() != "2.0" ||
            !message.TryGetProperty("method", out JsonElement methodElement) || methodElement.ValueKind != JsonValueKind.String ||
            string.IsNullOrEmpty(methodElement.GetString()))
        {
            return Error(400, id, InvalidRequest, "Expected a JSON-RPC 2.0 request with a method.");
        }

        string method = methodElement.GetString()!;
        JsonElement parameters = default;
        if (message.TryGetProperty("params", out JsonElement paramsElement))
        {
            if (paramsElement.ValueKind != JsonValueKind.Object)
            {
                return Error(400, id, InvalidRequest, "params must be an object.");
            }

            parameters = paramsElement;
        }

        if (!hasId)
        {
            // A notification needs no answer, and this server acts on none.
            return new HttpResponse(202, Array.Empty<byte>());
        }

        if (method == "initialize")
        {
            return Initialize(id, parameters);
        }

        string? headerVersion = request.Header("MCP-Protocol-Version");
        bool carriesMeta = parameters.ValueKind == JsonValueKind.Object && parameters.TryGetProperty("_meta", out JsonElement probe) &&
            probe.ValueKind == JsonValueKind.Object && probe.TryGetProperty(MetaPrefix + "protocolVersion", out _);
        // MCP 2025-03-26 predates the MCP-Protocol-Version HTTP header; post-initialize
        // requests that carry neither 2026-07-28 _meta nor MCP headers are treated as 2025-03-26.
        bool isHeaderlessLegacy = !carriesMeta && headerVersion is null && request.Header("Mcp-Method") is null;
        if (!carriesMeta && (isHeaderlessLegacy || (headerVersion is not null && LegacyVersions.Contains(headerVersion))))
        {
            return await HandleLegacyAsync(id, method, parameters, cancellation).ConfigureAwait(false);
        }

        if (headerVersion is null)
        {
            return Error(400, id, HeaderMismatch, "Header mismatch: the MCP-Protocol-Version header is required.");
        }

        string? headerMethod = request.Header("Mcp-Method");
        if (headerMethod is null)
        {
            return Error(400, id, HeaderMismatch, "Header mismatch: the Mcp-Method header is required.");
        }

        if (!string.Equals(headerMethod, method, StringComparison.Ordinal))
        {
            return Error(400, id, HeaderMismatch, "Header mismatch: Mcp-Method header value '" + headerMethod + "' does not match body value '" + method + "'.");
        }

        if (parameters.ValueKind != JsonValueKind.Object || !parameters.TryGetProperty("_meta", out JsonElement meta) || meta.ValueKind != JsonValueKind.Object ||
            !meta.TryGetProperty(MetaPrefix + "protocolVersion", out JsonElement metaVersion) || metaVersion.ValueKind != JsonValueKind.String)
        {
            return Error(400, id, InvalidParams, "params._meta must carry " + MetaPrefix + "protocolVersion.");
        }

        if (!meta.TryGetProperty(MetaPrefix + "clientCapabilities", out JsonElement capabilities) || capabilities.ValueKind != JsonValueKind.Object)
        {
            return Error(400, id, InvalidParams, "params._meta must carry " + MetaPrefix + "clientCapabilities.");
        }

        string requestedVersion = metaVersion.GetString()!;
        if (!string.Equals(headerVersion, requestedVersion, StringComparison.Ordinal))
        {
            return Error(400, id, HeaderMismatch, "Header mismatch: MCP-Protocol-Version header value '" + headerVersion + "' does not match body value '" + requestedVersion + "'.");
        }

        if (requestedVersion != ProtocolVersion)
        {
            return Unsupported(id, requestedVersion, "Unsupported protocol version");
        }

        if (method == "tools/call")
        {
            string? headerName = DecodeHeaderValue(request.Header("Mcp-Name"));
            string? bodyName = parameters.TryGetProperty("name", out JsonElement nameElement) && nameElement.ValueKind == JsonValueKind.String ? nameElement.GetString() : null;
            if (headerName is null)
            {
                return Error(400, id, HeaderMismatch, "Header mismatch: tools/call needs a well-formed Mcp-Name header.");
            }

            if (bodyName is not null && !string.Equals(headerName, bodyName, StringComparison.Ordinal))
            {
                return Error(400, id, HeaderMismatch, "Header mismatch: Mcp-Name header value '" + headerName + "' does not match body value '" + bodyName + "'.");
            }
        }

        return method switch
        {
            "server/discover" => Discover(id),
            "tools/list" => ListTools(id, parameters, legacy: false),
            "tools/call" => await CallToolAsync(id, parameters, legacy: false, cancellation).ConfigureAwait(false),
            _ => Error(404, id, MethodNotFound, "Method not found: " + method),
        };
    }

    /// <summary>
    /// A request after a legacy <c>initialize</c>. Errors are JSON-RPC errors in
    /// a 200 response, because these clients read a 404 as an ended session.
    /// </summary>
    private async Task<HttpResponse> HandleLegacyAsync(JsonElement id, string method, JsonElement parameters, CancellationToken cancellation)
    {
        return method switch
        {
            "ping" => Result(id, _ => { }, legacy: true),
            "tools/list" => ListTools(id, parameters, legacy: true),
            "tools/call" => await CallToolAsync(id, parameters, legacy: true, cancellation).ConfigureAwait(false),
            _ => Error(200, id, MethodNotFound, "Method not found: " + method),
        };
    }

    private HttpResponse Initialize(JsonElement id, JsonElement parameters)
    {
        // Initialization-based negotiation: echo a supported requested version, else offer the newest.
        string requested = parameters.ValueKind == JsonValueKind.Object && parameters.TryGetProperty("protocolVersion", out JsonElement version) &&
            version.ValueKind == JsonValueKind.String ? version.GetString()! : string.Empty;
        string chosen = LegacyVersions.Contains(requested) ? requested : LegacyVersions[0];
        return Result(id, writer =>
        {
            writer.WriteString("protocolVersion", chosen);
            WriteCapabilities(writer);
            writer.WriteStartObject("serverInfo");
            WriteImplementation(writer);
            writer.WriteEndObject();
            writer.WriteString("instructions", Instructions);
        }, legacy: true);
    }

    private static void WriteCapabilities(Utf8JsonWriter writer)
    {
        writer.WriteStartObject("capabilities");
        writer.WriteStartObject("tools");
        writer.WriteEndObject();
        writer.WriteEndObject();
    }

    private void WriteImplementation(Utf8JsonWriter writer)
    {
        writer.WriteString("name", "agent-monkey");
        writer.WriteString("title", "Agent Monkey");
        writer.WriteString("version", identity.ExtensionVersion);
    }

    private HttpResponse Discover(JsonElement id) => Result(id, writer =>
    {
        writer.WriteStartArray("supportedVersions");
        writer.WriteStringValue(ProtocolVersion);
        writer.WriteEndArray();
        WriteCapabilities(writer);
        writer.WriteString("instructions", Instructions);
        WriteCacheHints(writer);
    });

    private HttpResponse ListTools(JsonElement id, JsonElement parameters, bool legacy)
    {
        if (parameters.ValueKind == JsonValueKind.Object && parameters.TryGetProperty("cursor", out JsonElement cursor) && cursor.ValueKind != JsonValueKind.Null)
        {
            return Error(200, id, InvalidParams, "Invalid cursor: tools/list returns every tool in one page.");
        }

        return Result(id, writer =>
        {
            writer.WritePropertyName("tools");
            writer.WriteRawValue(ToolsArray, skipInputValidation: true);
            if (!legacy)
            {
                WriteCacheHints(writer);
            }
        }, legacy);
    }

    private async Task<HttpResponse> CallToolAsync(JsonElement id, JsonElement parameters, bool legacy, CancellationToken cancellation)
    {
        if (parameters.ValueKind != JsonValueKind.Object || !parameters.TryGetProperty("name", out JsonElement nameElement) || nameElement.ValueKind != JsonValueKind.String)
        {
            return Error(200, id, InvalidParams, "tools/call needs params.name.");
        }

        string name = nameElement.GetString()!;
        GeneratedOperation? operation = GeneratedOperations.All.FirstOrDefault(candidate => !candidate.TransportOnly && candidate.Name == name);
        if (operation is null)
        {
            return Error(200, id, InvalidParams, "Unknown tool: " + name);
        }

        byte[] arguments;
        if (!parameters.TryGetProperty("arguments", out JsonElement argumentsElement) || argumentsElement.ValueKind == JsonValueKind.Null)
        {
            arguments = "{}"u8.ToArray();
        }
        else if (argumentsElement.ValueKind == JsonValueKind.Object)
        {
            arguments = Encoding.UTF8.GetBytes(argumentsElement.GetRawText());
        }
        else
        {
            return Error(200, id, InvalidParams, "tools/call arguments must be an object.");
        }

        OperationOutcome outcome = await runner.RunAsync(operation, arguments, cancellation).ConfigureAwait(false);
        return Result(id, writer =>
        {
            string mimeType = string.Empty;
            string base64 = string.Empty;
            string summaryText = string.Empty;
            bool hasImage = outcome.Payload is not null &&
                AgentMonkey.Core.Visual.CaptureHelpers.TryExtractMcpImage(outcome.Payload, out mimeType, out base64, out summaryText);
            writer.WriteStartArray("content");
            if (hasImage)
            {
                writer.WriteStartObject();
                writer.WriteString("type", "image");
                writer.WriteString("data", base64);
                writer.WriteString("mimeType", mimeType);
                writer.WriteEndObject();

                writer.WriteStartObject();
                writer.WriteString("type", "text");
                writer.WriteString("text", summaryText);
                writer.WriteEndObject();
            }
            else
            {
                writer.WriteStartObject();
                writer.WriteString("type", "text");
                writer.WriteString("text", Encoding.UTF8.GetString(outcome.Payload ?? AgentMonkeyServer.ErrorBody(outcome.Code, outcome.Message)));
                writer.WriteEndObject();
            }

            writer.WriteEndArray();
            if (outcome.Payload is not null)
            {
                writer.WritePropertyName("structuredContent");
                // Avoid duplicating megabytes of raw base64 inside structuredContent when the image is already in content[0].
                writer.WriteRawValue(hasImage ? Encoding.UTF8.GetBytes(summaryText) : outcome.Payload, skipInputValidation: true);
            }

            writer.WriteBoolean("isError", outcome.Payload is null);
        }, legacy);
    }

    private HttpResponse Unsupported(JsonElement id, string requested, string message)
    {
        return Error(400, id, UnsupportedProtocolVersion, message, writer =>
        {
            writer.WriteStartArray("supported");
            writer.WriteStringValue(ProtocolVersion);
            foreach (string legacy in LegacyVersions)
            {
                writer.WriteStringValue(legacy);
            }

            writer.WriteEndArray();
            writer.WriteString("requested", requested);
        });
    }

    private static void WriteCacheHints(Utf8JsonWriter writer)
    {
        writer.WriteNumber("ttlMs", CacheTtlMilliseconds);

        // Only callers holding this user's token see these results.
        writer.WriteString("cacheScope", "private");
    }

    /// <summary>A result; 2026-07-28 results also carry <c>resultType</c> and the server's identity in <c>_meta</c>.</summary>
    private HttpResponse Result(JsonElement id, Action<Utf8JsonWriter> writeFields, bool legacy = false)
    {
        byte[] body = ContractJson.Write(writer =>
        {
            writer.WriteStartObject();
            writer.WriteString("jsonrpc", "2.0");
            WriteId(writer, id);
            writer.WriteStartObject("result");
            if (!legacy)
            {
                writer.WriteString("resultType", "complete");
            }

            writeFields(writer);
            if (!legacy)
            {
                writer.WriteStartObject("_meta");
                writer.WriteStartObject(MetaPrefix + "serverInfo");
                WriteImplementation(writer);
                writer.WriteEndObject();
                writer.WriteEndObject();
            }

            writer.WriteEndObject();
            writer.WriteEndObject();
        });
        return new HttpResponse(200, body);
    }

    /// <summary>A JSON-RPC error. <paramref name="id"/> is undefined when the request id could not be read.</summary>
    internal static HttpResponse Error(int status, JsonElement id, int code, string message, Action<Utf8JsonWriter>? writeData = null)
    {
        byte[] body = ContractJson.Write(writer =>
        {
            writer.WriteStartObject();
            writer.WriteString("jsonrpc", "2.0");
            WriteId(writer, id);
            writer.WriteStartObject("error");
            writer.WriteNumber("code", code);
            writer.WriteString("message", message);
            if (writeData is not null)
            {
                writer.WriteStartObject("data");
                writeData(writer);
                writer.WriteEndObject();
            }

            writer.WriteEndObject();
            writer.WriteEndObject();
        });
        return new HttpResponse(status, body);
    }

    private static void WriteId(Utf8JsonWriter writer, JsonElement id)
    {
        if (id.ValueKind == JsonValueKind.String)
        {
            writer.WriteString("id", id.GetString());
        }
        else if (id.ValueKind == JsonValueKind.Number)
        {
            writer.WriteNumber("id", id.GetInt64());
        }
    }

    private static bool IsValidId(JsonElement id) =>
        id.ValueKind == JsonValueKind.String || (id.ValueKind == JsonValueKind.Number && id.TryGetInt64(out _));

    /// <summary>Decodes the <c>=?base64?...?=</c> form MCP clients use for header values that are not plain ASCII.</summary>
    internal static string? DecodeHeaderValue(string? value)
    {
        if (value is null || !value.StartsWith(Base64Prefix, StringComparison.Ordinal) || !value.EndsWith(Base64Suffix, StringComparison.Ordinal) ||
            value.Length < Base64Prefix.Length + Base64Suffix.Length)
        {
            return value;
        }

        try
        {
            string encoded = value.Substring(Base64Prefix.Length, value.Length - Base64Prefix.Length - Base64Suffix.Length);
            return new UTF8Encoding(false, true).GetString(Convert.FromBase64String(encoded));
        }
        catch (Exception exception) when (exception is FormatException or ArgumentException)
        {
            return null;
        }
    }

    private static byte[] LoadToolsArray()
    {
        using Stream stream = typeof(McpEndpoint).Assembly.GetManifestResourceStream("AgentMonkey.Core.tools.json")
            ?? throw new InvalidOperationException("The generated tool list is not embedded in AgentMonkey.Core.");
        using var copy = new MemoryStream();
        stream.CopyTo(copy);
        using JsonDocument document = JsonDocument.Parse(copy.ToArray());
        JsonElement tools = document.RootElement.GetProperty("tools");
        return ContractJson.Write(writer => tools.WriteTo(writer));
    }
}
