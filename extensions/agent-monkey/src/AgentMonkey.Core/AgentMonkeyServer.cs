using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using AgentMonkey.Core.Activity;
using AgentMonkey.Core.CompanionTools;
using AgentMonkey.Core.Contracts;
using AgentMonkey.Core.Generated;
using AgentMonkey.Core.Http;
using AgentMonkey.Core.Json;
using AgentMonkey.Core.Mcp;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Terminal;

namespace AgentMonkey.Core;

/// <summary>Facts about the running server that only the host knows.</summary>
public sealed class ServerIdentity
{
    public ServerIdentity(string extensionVersion, string hostVersion, int processId, DateTimeOffset startedAtUtc)
    {
        ExtensionVersion = extensionVersion;
        HostVersion = hostVersion;
        ProcessId = processId;
        StartedAtUtc = startedAtUtc.ToUniversalTime();
    }

    public string ExtensionVersion { get; }
    public string HostVersion { get; }
    public int ProcessId { get; }
    public DateTimeOffset StartedAtUtc { get; }
}

/// <summary>
/// Writes one operation's result object. Runs on the host's UI thread; throws
/// <see cref="OperationException"/> for problems the caller can act on.
/// </summary>
public delegate void HostOperation(JsonElement input, Utf8JsonWriter output);

/// <summary>What the host supplies to the server.</summary>
public sealed class AgentMonkeyServerOptions
{
    public AgentMonkeyServerOptions(
        ServerIdentity identity,
        IReadOnlyDictionary<string, HostOperation> operations,
        UiWorkQueue queue,
        Func<string?> readToken,
        Action<string> log)
    {
        Identity = identity;
        Operations = operations;
        Queue = queue;
        ReadToken = readToken;
        Log = log;
    }

    public ServerIdentity Identity { get; }

    /// <summary>One handler for every generated operation except health and off-UI async operations.</summary>
    public IReadOnlyDictionary<string, HostOperation> Operations { get; }

    /// <summary>Optional async operations handled off Altium's UI thread (still dispatching host calls through <see cref="Queue"/>).</summary>
    public IReadOnlyDictionary<string, AsyncOffUiOperation>? OffUiOperations { get; init; }

    public UiWorkQueue Queue { get; }

    /// <summary>Returns the current token, or null when none is installed.</summary>
    public Func<string?> ReadToken { get; }

    public Action<string> Log { get; }

    public int Port { get; init; } = AgentMonkeyServer.DefaultPort;

    /// <summary>
    /// When true and <see cref="Port"/> is occupied, automatically scan consecutive loopback ports
    /// up to <see cref="FallbackPortCount"/> slots (default 8770..8789) so multiple Altium instances
    /// can serve concurrently. Disabled when the user explicitly pins <c>AGENT_MONKEY_PORT</c>.
    /// </summary>
    public bool AllowPortFallback { get; init; }

    /// <summary>Maximum number of consecutive ports to try when <see cref="AllowPortFallback"/> is true.</summary>
    public int FallbackPortCount { get; init; } = AgentMonkeyServer.DefaultFallbackPortCount;

    /// <summary>Optional folder containing the packaged static HTML docs served under /docs/.</summary>
    public string? DocsDirectory { get; init; }

    /// <summary>Optional shared live activity &amp; agent message store displayed in the GUI panel.</summary>
    public ActivityLogStore? Activity { get; init; }

    /// <summary>Optional read-only cross-probe handler invoked by <c>POST /views/&lt;token&gt;/probe</c>.</summary>
    public Func<ViewProbeRequest, CancellationToken, Task<ViewProbeResult>>? ViewProbe { get; init; }

    /// <summary>Optional live Altium workspace context snapshot provider for the embedded Agent Terminal.</summary>
    public Func<CancellationToken, Task<TerminalContextSnapshot>>? TerminalContext { get; init; }

    /// <summary>Optional lock-free cached rendered theme provider ("light" or "dark") so terminal HTML never blocks on the host UI queue.</summary>
    public Func<string>? TerminalTheme { get; init; }

    /// <summary>Optional host callback invoked when the user clicks Pop Out in the Agent Terminal.</summary>
    public Action<string?>? TerminalPopOut { get; init; }

    /// <summary>Optional path for persisting customized Agent Terminal startup prompt settings.</summary>
    public string? TerminalSettingsPath { get; init; }

    /// <summary>Optional cross-probe handler invoked when the user clicks a designator or altium:// link in Agent Terminal.</summary>
    public Func<TerminalProbeRequest, CancellationToken, Task<TerminalProbeResult>>? TerminalProbe { get; init; }
}

/// <summary>
/// The Agent Monkey loopback server: request checks, then two doors onto the
/// generated operation list, the JSON API at <c>/api/v1/ops/&lt;name&gt;</c>
/// and MCP at <c>/mcp</c>.
/// </summary>
public sealed class AgentMonkeyServer : IDisposable
{
    public const int DefaultPort = 8770;
    public const int DefaultFallbackPortCount = 20;
    public const int DefaultFallbackPortEnd = DefaultPort + DefaultFallbackPortCount - 1;
    public const int MinimumPort = 1024;
    public const int MaximumPort = 65535;
    public const string PortEnvironmentVariable = "AGENT_MONKEY_PORT";
    public const string HealthOperation = "health";

    /// <summary>
    /// Resolves the listening port and whether it was explicitly configured via <paramref name="rawValue"/>
    /// or <c>AGENT_MONKEY_PORT</c>. When not explicitly set (or outside 1024..65535), returns
    /// <see cref="DefaultPort"/> with <c>IsExplicit = false</c>.
    /// </summary>
    public static (int Port, bool IsExplicit) ResolvePortSelection(string? rawValue = null)
    {
        string? candidate = rawValue ?? Environment.GetEnvironmentVariable(PortEnvironmentVariable);
        if (!string.IsNullOrWhiteSpace(candidate) &&
            int.TryParse(candidate.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out int parsed) &&
            parsed >= MinimumPort && parsed <= MaximumPort)
        {
            return (parsed, true);
        }

        return (DefaultPort, false);
    }

    /// <summary>
    /// Resolves the listening port from <paramref name="rawValue"/> (or <c>AGENT_MONKEY_PORT</c>
    /// when omitted), falling back to <see cref="DefaultPort"/> if unset or outside 1024..65535.
    /// </summary>
    public static int ResolvePort(string? rawValue = null) => ResolvePortSelection(rawValue).Port;

    private readonly AgentMonkeyServerOptions options;
    private readonly ActivityLogStore activity;
    private readonly OperationRunner runner;
    private readonly McpEndpoint mcp;
    private readonly LoopbackServer server;
    private readonly DynamicViewsRegistry views;
    private readonly TerminalSessionManager terminal;
    private readonly CompanionToolProbe companionTools;

    public AgentMonkeyServer(AgentMonkeyServerOptions options)
    {
        this.options = options;
        activity = options.Activity ?? new ActivityLogStore();
        views = new DynamicViewsRegistry(options.ViewProbe);
        var promptStore = new TerminalPromptStore(options.TerminalSettingsPath);
        companionTools = new CompanionToolProbe(
            extraPathDirsProvider: () => promptStore.LoadSettings().ExtraPathDirs,
            log: options.Log);
        var offUiOperations = new Dictionary<string, AsyncOffUiOperation>(StringComparer.Ordinal)
        {
            ["get_webview_responses"] = views.WriteResponsesOperationAsync,
        };
        if (options.OffUiOperations is not null)
        {
            foreach (KeyValuePair<string, AsyncOffUiOperation> entry in options.OffUiOperations)
            {
                if (string.Equals(entry.Key, HealthOperation, StringComparison.Ordinal) ||
                    offUiOperations.ContainsKey(entry.Key) ||
                    options.Operations.ContainsKey(entry.Key))
                {
                    throw new InvalidOperationException("Duplicate operation registration for '" + entry.Key + "'.");
                }

                offUiOperations[entry.Key] = entry.Value;
            }
        }

        if (options.Operations.ContainsKey(HealthOperation))
        {
            throw new InvalidOperationException("Built-in health operation cannot also be registered in Operations.");
        }

        RequireHandlerForEveryOperation(options.Operations.Keys.Concat(offUiOperations.Keys).Append(HealthOperation));
        runner = new OperationRunner(options.Operations, options.Queue, options.Log, activity, offUiOperations);
        mcp = new McpEndpoint(options.Identity, runner);
        terminal = new TerminalSessionManager(
            () => Port,
            options.Identity,
            options.Log,
            options.TerminalContext,
            options.TerminalPopOut,
            promptStore,
            options.TerminalProbe,
            options.TerminalTheme);
        server = new LoopbackServer(options.Port, HandleAsync, Error, options.Log, HandleWebSocketUpgradeAsync);
    }

    public int Port => server.Port;

    public string BaseUrl => "http://127.0.0.1:" + Port.ToString(CultureInfo.InvariantCulture);

    public DynamicViewsRegistry Views => views;

    public TerminalSessionManager Terminal => terminal;

    public ActivityLogStore Activity => activity;

    public CompanionToolProbe CompanionTools => companionTools;

    /// <summary>Binds the port (or next free fallback port if enabled). Throws <see cref="PortInUseException"/> if unavailable.</summary>
    public void Start()
    {
        int maxFallbackPort = 0;
        if (options.AllowPortFallback && options.Port > 0 && options.FallbackPortCount > 1)
        {
            maxFallbackPort = Math.Min(MaximumPort, options.Port + options.FallbackPortCount - 1);
        }

        server.Start(maxFallbackPort);
        companionTools.StartWarmup();
        if (options.AllowPortFallback && options.Port > 0 && Port != options.Port)
        {
            options.Log("Port " + options.Port.ToString(CultureInfo.InvariantCulture) +
                " was in use by another instance; serving on " + Port.ToString(CultureInfo.InvariantCulture) + ".");
        }

        options.Log("listening on " + BaseUrl);
    }

    public void Dispose()
    {
        companionTools.Dispose();
        terminal.Dispose();
        server.Dispose();
    }

    internal static void RequireHandlerForEveryOperation(IEnumerable<string> implemented)
    {
        var expected = GeneratedOperations.All.Select(operation => operation.Name).ToHashSet(StringComparer.Ordinal);
        var actual = implemented.ToHashSet(StringComparer.Ordinal);
        if (!expected.SetEquals(actual))
        {
            throw new InvalidOperationException(
                "Handlers do not match the generated operation list. Missing: [" +
                string.Join(", ", expected.Except(actual)) + "]; unexpected: [" + string.Join(", ", actual.Except(expected)) + "].");
        }
    }

    private Task<WebSocketUpgradeDecision?> HandleWebSocketUpgradeAsync(HttpRequest request, CancellationToken cancellation) =>
        terminal.TryUpgradeWebSocketAsync(request, Error, cancellation);

    private Task<HttpResponse> HandleAsync(HttpRequest request, CancellationToken cancellation)
    {
        bool isDocs = StaticDocsHandler.IsDocsPath(request.Path);
        bool isLlmsTxt = StaticDocsHandler.IsLlmsTxtPath(request.Path);
        bool isView = DynamicViewsRegistry.IsViewPath(request.Path);
        bool isTerminal = TerminalSessionManager.IsTerminalPath(request.Path);
        string? refusal = RefuseUnlessLoopbackClient(request, allowSameOriginBrowser: isDocs || isLlmsTxt || isView || isTerminal);
        if (refusal is not null)
        {
            return Task.FromResult(Error(403, refusal, refusal == "bad_host"
                ? "The Host header must name 127.0.0.1 or localhost on port " + Port + "."
                : "Browser-origin requests are not accepted."));
        }

        if (isLlmsTxt)
        {
            return Task.FromResult(StaticDocsHandler.HandleLlmsTxt(request, options.DocsDirectory, Port, Error));
        }

        if (isDocs)
        {
            return Task.FromResult(StaticDocsHandler.Handle(request, options.DocsDirectory, Error));
        }

        if (isView)
        {
            return views.HandleAsync(request, Error, cancellation);
        }

        if (isTerminal)
        {
            return terminal.HandleHttpAsync(request, Error, cancellation);
        }

        if (request.Path == McpEndpoint.Path)
        {
            // MCP 2026-07-28 has no GET stream and no sessions to DELETE.
            HttpResponse? refused = RefuseUnlessMethod(request, "POST") ?? RefuseUnlessAuthorized(request);
            return refused is not null ? Task.FromResult(refused) : mcp.HandleAsync(request, cancellation);
        }

        GeneratedOperation? operation = GeneratedOperations.All.FirstOrDefault(candidate => candidate.Path == request.Path);
        if (operation is null)
        {
            return Task.FromResult(Error(404, "not_found", "No Agent Monkey route exists for " + request.Path + "."));
        }

        HttpResponse? wrongMethod = RefuseUnlessMethod(request, operation.Method);
        if (wrongMethod is not null)
        {
            return Task.FromResult(wrongMethod);
        }

        if (operation.Name == HealthOperation)
        {
            return Task.FromResult(Health());
        }

        HttpResponse? unauthorized = RefuseUnlessAuthorized(request);
        return unauthorized is not null ? Task.FromResult(unauthorized) : RunAsync(operation, request, cancellation);
    }

    private static HttpResponse? RefuseUnlessMethod(HttpRequest request, string method)
    {
        if (string.Equals(request.Method, method, StringComparison.Ordinal))
        {
            return null;
        }

        HttpResponse refused = Error(405, "method_not_allowed", request.Path + " accepts " + method + " only.");
        refused.ExtraHeaders["Allow"] = method;
        return refused;
    }

    /// <summary>Returns an error code when a request is not from a local non-browser client.</summary>
    internal string? RefuseUnlessLoopbackClient(HttpRequest request, bool allowSameOriginBrowser = false)
    {
        string port = Port.ToString(CultureInfo.InvariantCulture);
        string? host = request.Header("Host");
        bool hostIsLoopback = host is not null &&
            (string.Equals(host, "127.0.0.1:" + port, StringComparison.Ordinal) ||
             string.Equals(host, "localhost:" + port, StringComparison.OrdinalIgnoreCase));
        if (!hostIsLoopback)
        {
            return "bad_host";
        }

        string? origin = request.Header("Origin");
        if (origin is null)
        {
            return null;
        }

        // Same-origin browser requests (such as @font-face woff2 loads inside /docs/) are allowed for static docs only.
        if (allowSameOriginBrowser &&
            (string.Equals(origin, "http://127.0.0.1:" + port, StringComparison.Ordinal) ||
             string.Equals(origin, "http://localhost:" + port, StringComparison.OrdinalIgnoreCase)))
        {
            return null;
        }

        // Browsers always send Origin on cross-origin requests; MCP and script clients do not.
        return "bad_origin";
    }

    private HttpResponse? RefuseUnlessAuthorized(HttpRequest request)
    {
        string? token = options.ReadToken();
        HttpResponse? refused = token is null
            ? Error(401, "unauthorized", "Agent Monkey has no access token; run install.ps1 to create one.")
            : AccessToken.Matches(request.Header("Authorization"), token)
                ? null
                : Error(401, "unauthorized", "Send Authorization: Bearer <token> with the content of the Agent Monkey token file.");
        refused?.ExtraHeaders.Add("WWW-Authenticate", "Bearer realm=\"agent-monkey\"");
        return refused;
    }

    private async Task<HttpResponse> RunAsync(GeneratedOperation operation, HttpRequest request, CancellationToken cancellation)
    {
        // An empty body means no arguments, so scripts can omit it.
        byte[] body = request.Body.Length == 0 ? "{}"u8.ToArray() : request.Body;
        OperationOutcome outcome = await runner.RunAsync(operation, body, cancellation).ConfigureAwait(false);
        return outcome.Payload is not null
            ? new HttpResponse(200, outcome.Payload)
            : Error(outcome.Status, outcome.Code, outcome.Message);
    }

    private HttpResponse Health()
    {
        ServerIdentity identity = options.Identity;
        byte[] body = ContractJson.WriteValidated<ServerInfo>(writer =>
        {
            writer.WriteStartObject();
            writer.WriteString("type", "agent_monkey.server_info");
            writer.WriteString("version", "a0");
            writer.WriteString("application", "agent-monkey");
            writer.WriteString("extension_version", identity.ExtensionVersion);
            writer.WriteString("host_version", identity.HostVersion);
            writer.WriteString("base_url", BaseUrl);
            writer.WriteNumber("port", Port);
            writer.WriteNumber("process_id", identity.ProcessId);
            writer.WriteString("started_at_utc", identity.StartedAtUtc.ToString("yyyy-MM-dd'T'HH:mm:ss.fff'Z'", CultureInfo.InvariantCulture));
            writer.WriteEndObject();
        });
        return new HttpResponse(200, body);
    }

    private static HttpResponse Error(int status, string code, string message) => new(status, ErrorBody(code, message));

    /// <summary>An <c>agent_monkey.error</c> object, as the JSON API and failed MCP tool calls carry it.</summary>
    internal static byte[] ErrorBody(string code, string message)
    {
        return ContractJson.WriteValidated<ErrorResult>(writer =>
        {
            writer.WriteStartObject();
            writer.WriteString("type", "agent_monkey.error");
            writer.WriteString("version", "a0");
            writer.WriteString("code", code);
            writer.WriteString("message", message);
            writer.WriteEndObject();
        });
    }
}
