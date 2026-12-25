using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using AgentMonkey.Bridge;
using AgentMonkey.Core.Http;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class BridgeTests
{
    [Fact]
    public void Bridge_options_parse_defaults_env_port_and_flags()
    {
        Assert.True(BridgeOptions.TryParse(Array.Empty<string>(), _ => null, out BridgeOptions? defaults, out string? err1));
        Assert.Null(err1);
        Assert.Equal("http://127.0.0.1:8770/mcp", defaults!.EndpointUri.AbsoluteUri);
        Assert.False(defaults.ShowHelp);

        Assert.True(BridgeOptions.TryParse(Array.Empty<string>(), name => name == "AGENT_MONKEY_PORT" ? "9123" : null, out BridgeOptions? envPort, out _));
        Assert.Equal("http://127.0.0.1:9123/mcp", envPort!.EndpointUri.AbsoluteUri);

        // Out-of-range env var falls back cleanly to 8770.
        Assert.True(BridgeOptions.TryParse(Array.Empty<string>(), _ => "80", out BridgeOptions? badEnv, out _));
        Assert.Equal("http://127.0.0.1:8770/mcp", badEnv!.EndpointUri.AbsoluteUri);

        Assert.True(BridgeOptions.TryParse(new[] { "--port", "8899", "--token-file", "C:\\tmp\\tok" }, _ => "9999", out BridgeOptions? cliPort, out _));
        Assert.Equal("http://127.0.0.1:8899/mcp", cliPort!.EndpointUri.AbsoluteUri);
        Assert.Equal("C:\\tmp\\tok", cliPort.TokenFilePath);

        Assert.True(BridgeOptions.TryParse(new[] { "--url=http://127.0.0.1:8775/mcp" }, _ => null, out BridgeOptions? cliUrl, out _));
        Assert.Equal("http://127.0.0.1:8775/mcp", cliUrl!.EndpointUri.AbsoluteUri);

        Assert.False(BridgeOptions.TryParse(new[] { "--port", "70000" }, _ => null, out _, out string? badPortErr));
        Assert.Contains("1024", badPortErr!, StringComparison.Ordinal);

        Assert.False(BridgeOptions.TryParse(new[] { "--unknown" }, _ => null, out _, out string? unknownErr));
        Assert.Contains("--unknown", unknownErr!, StringComparison.Ordinal);
    }

    [Fact]
    public async Task Bridge_forwards_mcp_session_and_suppresses_202_notifications()
    {
        using var host = new TestServer();
        string tokenFile = Path.Combine(Path.GetTempPath(), "am-bridge-tok-" + Guid.NewGuid().ToString("N"));
        File.WriteAllText(tokenFile, TestServer.Token, new UTF8Encoding(false));

        try
        {
            var lines = new[]
            {
                "\uFEFF{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{\"protocolVersion\":\"2025-06-18\",\"capabilities\":{},\"clientInfo\":{\"name\":\"test\",\"version\":\"1.0\"}}}",
                "{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}",
                "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/list\",\"params\":{}}",
                "{\"jsonrpc\":\"2.0\",\"id\":\"s-3\",\"method\":\"tools/call\",\"params\":{\"name\":\"get_session\",\"arguments\":{}}}",
            };

            var input = new StringReader(string.Join("\n", lines) + "\n");
            var output = new StringWriter();
            var stderr = new StringWriter();
            var options = new BridgeOptions(new Uri("http://127.0.0.1:" + host.Port + "/mcp"), tokenFile);
            using var httpClient = BridgeSession.CreateDefaultHttpClient();
            var session = new BridgeSession(options, httpClient, input, output, stderr);

            int exitCode = await session.RunAsync(CancellationToken.None);
            Assert.Equal(0, exitCode);
            Assert.Equal(string.Empty, stderr.ToString());

            string[] outLines = output.ToString().Split(new[] { "\r\n", "\n" }, StringSplitOptions.RemoveEmptyEntries);
            // 4 input lines (including 1 notification) -> exactly 3 JSON-RPC response lines!
            Assert.Equal(3, outLines.Length);

            using (JsonDocument initDoc = JsonDocument.Parse(outLines[0]))
            {
                Assert.Equal(1, initDoc.RootElement.GetProperty("id").GetInt32());
                Assert.Equal("2025-06-18", initDoc.RootElement.GetProperty("result").GetProperty("protocolVersion").GetString());
            }

            using (JsonDocument listDoc = JsonDocument.Parse(outLines[1]))
            {
                Assert.Equal(2, listDoc.RootElement.GetProperty("id").GetInt32());
                Assert.True(listDoc.RootElement.GetProperty("result").GetProperty("tools").GetArrayLength() > 0);
            }

            using (JsonDocument callDoc = JsonDocument.Parse(outLines[2]))
            {
                Assert.Equal("s-3", callDoc.RootElement.GetProperty("id").GetString());
                Assert.False(callDoc.RootElement.GetProperty("result").GetProperty("isError").GetBoolean());
                Assert.Equal(
                    "C:/work/board.PrjPcb",
                    callDoc.RootElement.GetProperty("result").GetProperty("structuredContent").GetProperty("focused_project_path").GetString());
            }
        }
        finally
        {
            File.Delete(tokenFile);
        }
    }

    [Fact]
    public async Task Bridge_reloads_token_file_and_retries_once_on_401()
    {
        using var host = new TestServer();
        const string initialToken = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
        const string rotatedToken = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
        host.CurrentToken = initialToken;

        string tokenFile = Path.Combine(Path.GetTempPath(), "am-bridge-rot-" + Guid.NewGuid().ToString("N"));
        File.WriteAllText(tokenFile, initialToken, new UTF8Encoding(false));

        try
        {
            using var pipe = new QueueTextReader();
            var output = new StringWriter();
            var stderr = new StringWriter();
            var options = new BridgeOptions(new Uri("http://127.0.0.1:" + host.Port + "/mcp"), tokenFile);
            using var httpClient = BridgeSession.CreateDefaultHttpClient();
            var session = new BridgeSession(options, httpClient, pipe, output, stderr);

            Task<int> runTask = Task.Run(() => session.RunAsync(CancellationToken.None));

            // 1. First request caches initialToken.
            pipe.Enqueue("{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{\"protocolVersion\":\"2025-06-18\"}}");
            await WaitForLineCountAsync(output, 1);

            // 2. Rotate token on both server and token file while bridge stays running.
            host.CurrentToken = rotatedToken;
            File.WriteAllText(tokenFile, rotatedToken, new UTF8Encoding(false));

            // 3. Next request hits 401 with stale cached token -> bridge reloads token file & retries transparently!
            pipe.Enqueue("{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"ping\",\"params\":{}}");
            pipe.Complete();

            int exitCode = await runTask;
            Assert.Equal(0, exitCode);

            string[] outLines = output.ToString().Split(new[] { "\r\n", "\n" }, StringSplitOptions.RemoveEmptyEntries);
            Assert.Equal(2, outLines.Length);
            using JsonDocument pingDoc = JsonDocument.Parse(outLines[1]);
            Assert.Equal(2, pingDoc.RootElement.GetProperty("id").GetInt32());
            Assert.True(pingDoc.RootElement.TryGetProperty("result", out _));
            Assert.False(pingDoc.RootElement.TryGetProperty("error", out _));
        }
        finally
        {
            File.Delete(tokenFile);
        }
    }

    [Fact]
    public async Task Bridge_handles_sse_event_stream_and_202_from_loopback_server()
    {
        const string token = "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc";
        string tokenFile = Path.Combine(Path.GetTempPath(), "am-bridge-sse-" + Guid.NewGuid().ToString("N"));
        File.WriteAllText(tokenFile, token, new UTF8Encoding(false));

        var capturedAuth = new List<string?>();
        using var server = new LoopbackServer(
            0,
            (req, _) =>
            {
                capturedAuth.Add(req.Header("Authorization"));
                string body = Encoding.UTF8.GetString(req.Body);
                if (body.Contains("notifications/ping", StringComparison.Ordinal))
                {
                    return Task.FromResult(new HttpResponse(202, Array.Empty<byte>()));
                }

                string sse = "event: message\r\ndata: {\"jsonrpc\":\"2.0\",\"id\":7,\"result\":{\"ok\":true}}\r\n\r\n";
                return Task.FromResult(new HttpResponse(200, Encoding.UTF8.GetBytes(sse), "text/event-stream; charset=utf-8"));
            },
            (status, code, msg) => new HttpResponse(status, Encoding.UTF8.GetBytes("{\"code\":\"" + code + "\",\"message\":\"" + msg + "\"}")),
            _ => { });
        server.Start();

        try
        {
            string stdin =
                "{\"jsonrpc\":\"2.0\",\"method\":\"notifications/ping\"}\n" +
                "{\"jsonrpc\":\"2.0\",\"id\":7,\"method\":\"ping\",\"params\":{}}\n";
            var output = new StringWriter();
            var stderr = new StringWriter();
            var options = new BridgeOptions(new Uri("http://127.0.0.1:" + server.Port + "/mcp"), tokenFile);
            using var httpClient = BridgeSession.CreateDefaultHttpClient();
            var session = new BridgeSession(options, httpClient, new StringReader(stdin), output, stderr);

            int exitCode = await session.RunAsync(CancellationToken.None);
            Assert.Equal(0, exitCode);
            Assert.Equal(2, capturedAuth.Count);
            Assert.All(capturedAuth, auth => Assert.Equal("Bearer " + token, auth));

            string[] outLines = output.ToString().Split(new[] { "\r\n", "\n" }, StringSplitOptions.RemoveEmptyEntries);
            Assert.Single(outLines);
            using JsonDocument doc = JsonDocument.Parse(outLines[0]);
            Assert.Equal(7, doc.RootElement.GetProperty("id").GetInt32());
            Assert.True(doc.RootElement.GetProperty("result").GetProperty("ok").GetBoolean());
        }
        finally
        {
            File.Delete(tokenFile);
        }
    }

    [Fact]
    public async Task Bridge_returns_json_rpc_error_32001_when_altium_is_not_running()
    {
        int closedPort = ReserveClosedLoopbackPort();
        string tokenFile = Path.Combine(Path.GetTempPath(), "am-bridge-down-" + Guid.NewGuid().ToString("N"));
        string emptyInstancesDir = Path.Combine(Path.GetTempPath(), "am-bridge-empty-inst-" + Guid.NewGuid().ToString("N"));
        File.WriteAllText(tokenFile, TestServer.Token, new UTF8Encoding(false));

        try
        {
            string stdin =
                "{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}\n" +
                "{\"jsonrpc\":\"2.0\",\"id\":42,\"method\":\"tools/list\",\"params\":{}}\n";
            var output = new StringWriter();
            var stderr = new StringWriter();
            var options = new BridgeOptions(new Uri("http://127.0.0.1:" + closedPort.ToString(CultureInfo.InvariantCulture) + "/mcp"), tokenFile);
            using var httpClient = BridgeSession.CreateDefaultHttpClient();
            var session = new BridgeSession(options, httpClient, new StringReader(stdin), output, stderr, instancesDirectory: emptyInstancesDir);

            int exitCode = await session.RunAsync(CancellationToken.None);
            Assert.Equal(0, exitCode);
            Assert.NotEmpty(stderr.ToString());

            string[] outLines = output.ToString().Split(new[] { "\r\n", "\n" }, StringSplitOptions.RemoveEmptyEntries);
            Assert.Single(outLines);
            using JsonDocument doc = JsonDocument.Parse(outLines[0]);
            Assert.Equal("2.0", doc.RootElement.GetProperty("jsonrpc").GetString());
            Assert.Equal(42, doc.RootElement.GetProperty("id").GetInt32());
            JsonElement error = doc.RootElement.GetProperty("error");
            Assert.Equal(BridgeSession.AltiumNotRunningErrorCode, error.GetProperty("code").GetInt32());
            Assert.Contains("127.0.0.1:" + closedPort.ToString(CultureInfo.InvariantCulture), error.GetProperty("message").GetString()!, StringComparison.Ordinal);
            Assert.Contains("Start Altium Designer", error.GetProperty("message").GetString()!, StringComparison.Ordinal);
        }
        finally
        {
            File.Delete(tokenFile);
        }
    }

    [Fact]
    public async Task Bridge_reports_active_other_instance_ports_and_prunes_dead_pids_on_connection_failure()
    {
        int closedPort = ReserveClosedLoopbackPort();
        string tokenFile = Path.Combine(Path.GetTempPath(), "am-bridge-multi-" + Guid.NewGuid().ToString("N"));
        string instancesDir = Path.Combine(Path.GetTempPath(), "am-bridge-inst-" + Guid.NewGuid().ToString("N"));
        File.WriteAllText(tokenFile, TestServer.Token, new UTF8Encoding(false));
        Directory.CreateDirectory(instancesDir);
        string deadFile = Path.Combine(instancesDir, "9991.json");
        string liveFile = Path.Combine(instancesDir, "4242.json");
        File.WriteAllText(deadFile, "{\"pid\":9991,\"port\":8772,\"altium_version\":\"26.1.1\",\"extension_version\":\"2026.12.25.0\",\"started_at_utc\":\"2026-12-25T09:00:00.000Z\",\"mcp_url\":\"http://127.0.0.1:8772/mcp\"}");
        File.WriteAllText(liveFile, "{\"pid\":4242,\"port\":8771,\"altium_version\":\"26.12.2\",\"extension_version\":\"2026.12.25.0\",\"started_at_utc\":\"2026-12-25T10:00:00.000Z\",\"mcp_url\":\"http://127.0.0.1:8771/mcp\"}");

        try
        {
            string stdin = "{\"jsonrpc\":\"2.0\",\"id\":7,\"method\":\"tools/list\",\"params\":{}}\n";
            var output = new StringWriter();
            var stderr = new StringWriter();
            var options = new BridgeOptions(new Uri("http://127.0.0.1:" + closedPort.ToString(CultureInfo.InvariantCulture) + "/mcp"), tokenFile);
            using var httpClient = BridgeSession.CreateDefaultHttpClient();
            var session = new BridgeSession(
                options,
                httpClient,
                new StringReader(stdin),
                output,
                stderr,
                instancesDirectory: instancesDir,
                isProcessAlive: pid => pid == 4242);

            int exitCode = await session.RunAsync(CancellationToken.None);
            Assert.Equal(0, exitCode);
            Assert.False(File.Exists(deadFile));
            Assert.True(File.Exists(liveFile));

            string[] outLines = output.ToString().Split(new[] { "\r\n", "\n" }, StringSplitOptions.RemoveEmptyEntries);
            Assert.Single(outLines);
            using JsonDocument doc = JsonDocument.Parse(outLines[0]);
            JsonElement error = doc.RootElement.GetProperty("error");
            Assert.Equal(BridgeSession.AltiumNotRunningErrorCode, error.GetProperty("code").GetInt32());
            string msg = error.GetProperty("message").GetString()!;
            Assert.Contains("Active Altium instance(s) detected on port(s): 8771", msg, StringComparison.Ordinal);
            Assert.Contains("AGENT_MONKEY_PORT=8771", msg, StringComparison.Ordinal);
            Assert.Contains("--port 8771", msg, StringComparison.Ordinal);
        }
        finally
        {
            File.Delete(tokenFile);
            if (Directory.Exists(instancesDir))
            {
                Directory.Delete(instancesDir, recursive: true);
            }
        }
    }

    [Fact]
    public void AgentMonkeyServer_ResolvePort_validates_bounds_and_defaults()
    {
        Assert.Equal(AgentMonkeyServer.DefaultPort, AgentMonkeyServer.ResolvePort(string.Empty));
        Assert.Equal(AgentMonkeyServer.DefaultPort, AgentMonkeyServer.ResolvePort("   "));
        Assert.Equal(AgentMonkeyServer.DefaultPort, AgentMonkeyServer.ResolvePort("80"));
        Assert.Equal(AgentMonkeyServer.DefaultPort, AgentMonkeyServer.ResolvePort("70000"));
        Assert.Equal(AgentMonkeyServer.DefaultPort, AgentMonkeyServer.ResolvePort("not-a-port"));
        Assert.Equal(1024, AgentMonkeyServer.ResolvePort("1024"));
        Assert.Equal(8870, AgentMonkeyServer.ResolvePort(" 8870 "));
        Assert.Equal(65535, AgentMonkeyServer.ResolvePort("65535"));
    }

    [Fact]
    public async Task DynamicViewsRegistry_caps_entries_at_32_and_emits_csp_and_frame_headers()
    {
        var views = new DynamicViewsRegistry();
        var urls = new List<string>();
        for (int i = 0; i < DynamicViewsRegistry.MaximumViews + 5; i++)
        {
            urls.Add(views.RegisterInlineHtml("<h1>View " + i.ToString(CultureInfo.InvariantCulture) + "</h1>", title: "View " + i));
        }

        IReadOnlyList<RegisteredViewInfo> listed = views.ListViews(100);
        Assert.Equal(DynamicViewsRegistry.MaximumViews, listed.Count);

        static HttpResponse Err(int status, string code, string message) =>
            new(status, Encoding.UTF8.GetBytes("{\"code\":\"" + code + "\",\"message\":\"" + message + "\"}"));

        // First 5 registered views must have been evicted.
        for (int i = 0; i < 5; i++)
        {
            HttpResponse evicted = await views.HandleAsync(
                new HttpRequest("GET", urls[i], new Dictionary<string, string>(), Array.Empty<byte>()),
                Err,
                CancellationToken.None);
            Assert.Equal(404, evicted.Status);
            Assert.Equal(DynamicViewsRegistry.ViewContentSecurityPolicy, evicted.ExtraHeaders["Content-Security-Policy"]);
            Assert.Equal("DENY", evicted.ExtraHeaders["X-Frame-Options"]);
        }

        // Most recent view is still served with CSP and X-Frame-Options: DENY.
        HttpResponse latest = await views.HandleAsync(
            new HttpRequest("GET", urls[urls.Count - 1], new Dictionary<string, string>(), Array.Empty<byte>()),
            Err,
            CancellationToken.None);
        Assert.Equal(200, latest.Status);
        Assert.Equal(DynamicViewsRegistry.ViewContentSecurityPolicy, latest.ExtraHeaders["Content-Security-Policy"]);
        Assert.Equal("DENY", latest.ExtraHeaders["X-Frame-Options"]);
    }

    private static int ReserveClosedLoopbackPort()
    {
        using var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        int port = ((IPEndPoint)listener.LocalEndpoint).Port;
        listener.Stop();
        return port;
    }

    private static async Task WaitForLineCountAsync(StringWriter writer, int expected)
    {
        DateTime deadline = DateTime.UtcNow.AddSeconds(5);
        while (DateTime.UtcNow < deadline)
        {
            string[] lines = writer.ToString().Split(new[] { "\r\n", "\n" }, StringSplitOptions.RemoveEmptyEntries);
            if (lines.Length >= expected)
            {
                return;
            }

            await Task.Delay(15);
        }

        throw new TimeoutException("Timed out waiting for " + expected + " output lines.");
    }

    private sealed class QueueTextReader : TextReader
    {
        private readonly Queue<string?> queue = new();
        private readonly SemaphoreSlim available = new(0);
        private bool completed;

        public void Enqueue(string line)
        {
            lock (queue)
            {
                queue.Enqueue(line);
            }

            available.Release();
        }

        public void Complete()
        {
            lock (queue)
            {
                if (completed)
                {
                    return;
                }

                completed = true;
                queue.Enqueue(null);
            }

            available.Release();
        }

        public override async Task<string?> ReadLineAsync()
        {
            await available.WaitAsync().ConfigureAwait(false);
            lock (queue)
            {
                return queue.Count > 0 ? queue.Dequeue() : null;
            }
        }

        public override ValueTask<string?> ReadLineAsync(CancellationToken cancellationToken) =>
            new ValueTask<string?>(ReadLineAsync());

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                available.Dispose();
            }

            base.Dispose(disposing);
        }
    }
}
