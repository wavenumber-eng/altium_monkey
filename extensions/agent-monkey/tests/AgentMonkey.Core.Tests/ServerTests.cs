using System;
using System.Collections.Generic;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using AgentMonkey.Core.Contracts;
using AgentMonkey.Core.Http;
using AgentMonkey.Core.Json;
using AgentMonkey.Core.Operations;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class ServerTests : IDisposable
{
    private readonly TestServer host = new TestServer();

    public void Dispose() => host.Dispose();

    [Fact]
    public void The_port_in_identity_json_is_the_server_port()
    {
        // Scripts and host tests take the port from identity.json; the module listens on DefaultPort.
        string? root = null;
        for (var folder = new System.IO.DirectoryInfo(AppContext.BaseDirectory); folder != null && root == null; folder = folder.Parent)
        {
            root = System.IO.File.Exists(System.IO.Path.Combine(folder.FullName, "identity.json")) ? folder.FullName : null;
        }

        Assert.NotNull(root);
        using JsonDocument identity = JsonDocument.Parse(System.IO.File.ReadAllText(System.IO.Path.Combine(root!, "identity.json")));
        Assert.Equal(AgentMonkeyServer.DefaultPort, identity.RootElement.GetProperty("port").GetInt32());
    }

    [Fact]
    public async Task Health_returns_a_valid_server_info_without_a_token()
    {
        (int status, string body) = await host.SendAsync("GET /health HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");

        Assert.Equal(200, status);
        JsonElement info = ContractJson.Read<ServerInfo>(Encoding.UTF8.GetBytes(body));
        Assert.Equal("agent_monkey.server_info", info.GetProperty("type").GetString());
        Assert.Equal("2026.11.13.0", info.GetProperty("extension_version").GetString());
        Assert.Equal(host.Port, info.GetProperty("port").GetInt32());
        Assert.Equal(4242, info.GetProperty("process_id").GetInt32());
        Assert.Equal("2026-11-13T12:00:00.000Z", info.GetProperty("started_at_utc").GetString());
        Assert.Equal("http://127.0.0.1:" + host.Port, info.GetProperty("base_url").GetString());
        Assert.Equal(JsonValueKind.Object, info.ValueKind);
    }

    [Fact]
    public async Task Localhost_host_is_accepted()
    {
        (int status, _) = await host.SendAsync("GET /health HTTP/1.1\r\nHost: LOCALHOST:" + host.Port + "\r\n\r\n");
        Assert.Equal(200, status);
    }

    [Theory]
    [InlineData("Host: evil.example\r\n")]
    [InlineData("Host: 127.0.0.1:1\r\n")]
    [InlineData("")]
    public async Task Other_hosts_are_refused(string hostHeader)
    {
        (int status, string body) = await host.SendAsync("GET /health HTTP/1.1\r\n" + hostHeader + "\r\n");
        Assert.Equal(403, status);
        Assert.Equal("bad_host", TestServer.Code(body));
    }

    [Fact]
    public async Task Browser_origins_are_refused_even_with_a_token()
    {
        (int status, string body) = await host.SendAsync(
            "POST /api/v1/ops/get_session HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nOrigin: http://127.0.0.1:" + host.Port +
            "\r\nAuthorization: Bearer " + TestServer.Token + "\r\nContent-Length: 2\r\n\r\n{}");
        Assert.Equal(403, status);
        Assert.Equal("bad_origin", TestServer.Code(body));
    }

    [Fact]
    public async Task Unknown_paths_and_wrong_methods_are_refused()
    {
        (int missing, string missingBody) = await host.SendAsync("GET /nope HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");
        Assert.Equal(404, missing);
        Assert.Equal("not_found", TestServer.Code(missingBody));

        (int wrong, string wrongBody) = await host.SendAsync("POST /health HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nContent-Length: 0\r\n\r\n");
        Assert.Equal(405, wrong);
        Assert.Equal("method_not_allowed", TestServer.Code(wrongBody));

        (int get, _) = await host.SendAsync("GET /api/v1/ops/get_session HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");
        Assert.Equal(405, get);
    }

    [Fact]
    public async Task Oversized_and_unsupported_transfer_encodings_are_refused_while_chunked_is_decoded()
    {
        (int large, string largeBody) = await host.SendAsync(
            "POST /health HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nContent-Length: " + (HttpRequestReader.MaximumBodyBytes + 1) + "\r\n\r\n");
        Assert.Equal(413, large);
        Assert.Equal("payload_too_large", TestServer.Code(largeBody));

        (int gzip, _) = await host.SendAsync(
            "POST /api/v1/ops/get_session HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nAuthorization: Bearer " + TestServer.Token +
            "\r\nTransfer-Encoding: gzip\r\n\r\n");
        Assert.Equal(501, gzip);

        (int chunkedOk, string chunkedBody) = await host.SendAsync(
            "POST /api/v1/ops/get_session HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nAuthorization: Bearer " + TestServer.Token +
            "\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n1\r\n{\r\n1\r\n}\r\n0\r\n\r\n");
        Assert.Equal(200, chunkedOk);
        Assert.Contains("\"agent_monkey.session\"", chunkedBody, StringComparison.Ordinal);

        string overHex = (HttpRequestReader.MaximumBodyBytes + 1).ToString("X", System.Globalization.CultureInfo.InvariantCulture);
        (int chunkedLarge, string chunkedLargeBody) = await host.SendAsync(
            "POST /api/v1/ops/get_session HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nAuthorization: Bearer " + TestServer.Token +
            "\r\nTransfer-Encoding: chunked\r\n\r\n" + overHex + "\r\n");
        Assert.Equal(413, chunkedLarge);
        Assert.Equal("payload_too_large", TestServer.Code(chunkedLargeBody));
    }

    [Fact]
    public async Task Malformed_requests_are_refused()
    {
        (int status, _) = await host.SendAsync("GET http://evil.example/health HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");
        Assert.Equal(400, status);

        (int duplicate, _) = await host.SendAsync(
            "GET /health HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nHost: evil.example\r\n\r\n");
        Assert.Equal(400, duplicate);
    }

    [Fact]
    public void A_second_server_on_the_same_port_fails_visibly()
    {
        using var second = new AgentMonkeyServer(new AgentMonkeyServerOptions(
            new ServerIdentity("x", string.Empty, 1, DateTimeOffset.UtcNow),
            FakeOperations(),
            new UiWorkQueue(new FakeUiInvoker(), () => false),
            () => null,
            _ => { })
        {
            Port = host.Port,
        });
        PortInUseException exception = Assert.Throws<PortInUseException>(second.Start);
        Assert.Equal(host.Port, exception.Port);
    }

    [Fact]
    public void A_missing_handler_stops_the_server_from_starting()
    {
        var operations = FakeOperations();
        operations.Remove("get_session");
        Assert.Throws<InvalidOperationException>(() => new AgentMonkeyServer(new AgentMonkeyServerOptions(
            new ServerIdentity("x", string.Empty, 1, DateTimeOffset.UtcNow),
            operations,
            new UiWorkQueue(new FakeUiInvoker(), () => false),
            () => null,
            _ => { })
        {
            Port = 0,
        }));
    }

    private static System.Collections.Generic.Dictionary<string, HostOperation> FakeOperations()
    {
        var operations = new System.Collections.Generic.Dictionary<string, HostOperation>();
        foreach (var operation in Generated.GeneratedOperations.All)
        {
            if (operation.Name != AgentMonkeyServer.HealthOperation)
            {
                operations[operation.Name] = (_, _) => { };
            }
        }

        return operations;
    }

    [Fact]
    public async Task Static_docs_serve_assets_with_same_origin_and_block_traversal_and_cross_origin()
    {
        string tempRoot = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "am-docs-test-" + Guid.NewGuid().ToString("N"));
        string docsDir = System.IO.Path.Combine(tempRoot, "docs");
        string assetsDir = System.IO.Path.Combine(docsDir, "assets");
        System.IO.Directory.CreateDirectory(assetsDir);
        System.IO.File.WriteAllText(System.IO.Path.Combine(docsDir, "index.html"), "<html><body>Agent Monkey Docs</body></html>");
        System.IO.File.WriteAllText(System.IO.Path.Combine(assetsDir, "font.woff2"), "WOF2");
        System.IO.File.WriteAllText(System.IO.Path.Combine(docsDir, "ignored.dll"), "MZ");
        System.IO.File.WriteAllText(System.IO.Path.Combine(tempRoot, "secret.txt"), "top-secret");

        try
        {
            using var host = new TestServer(docsDirectory: docsDir);

            (int redirectStatus, _) = await host.SendAsync("GET /docs HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");
            Assert.Equal(302, redirectStatus);

            (int indexStatus, string indexBody) = await host.SendAsync("GET /docs/ HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");
            Assert.Equal(200, indexStatus);
            Assert.Contains("Agent Monkey Docs", indexBody);

            (int fontStatus, string fontBody) = await host.SendAsync(
                "GET /docs/assets/font.woff2?v=1 HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port +
                "\r\nOrigin: http://127.0.0.1:" + host.Port + "\r\n\r\n");
            Assert.Equal(200, fontStatus);
            Assert.Equal("WOF2", fontBody);

            (int crossOriginStatus, string crossOriginBody) = await host.SendAsync(
                "GET /docs/index.html HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port +
                "\r\nOrigin: https://evil.example\r\n\r\n");
            Assert.Equal(403, crossOriginStatus);
            Assert.Equal("bad_origin", TestServer.Code(crossOriginBody));

            (int traversalStatus, _) = await host.SendAsync("GET /docs/%2e%2e/secret.txt HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");
            Assert.Equal(400, traversalStatus);

            (int dllStatus, _) = await host.SendAsync("GET /docs/ignored.dll HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");
            Assert.Equal(404, dllStatus);

            (int postStatus, _) = await host.SendAsync("POST /docs/index.html HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\nContent-Length: 0\r\n\r\n");
            Assert.Equal(405, postStatus);
        }
        finally
        {
            System.IO.Directory.Delete(tempRoot, recursive: true);
        }
    }

    [Fact]
    public async Task Dynamic_views_serve_registered_files_and_inline_html_safely()
    {
        string tempDir = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "am-view-test-" + Guid.NewGuid().ToString("N"));
        System.IO.Directory.CreateDirectory(tempDir);
        string reportPath = System.IO.Path.Combine(tempDir, "review.html");
        System.IO.File.WriteAllText(reportPath, "<html><body>DRC Summary</body></html>");
        System.IO.File.WriteAllText(System.IO.Path.Combine(tempDir, "style.css"), "body { color: #f0f0f0; }");

        try
        {
            using var host = new TestServer();
            string fileRel = host.Server.Views.RegisterFile(reportPath);
            string inlineRel = host.Server.Views.RegisterInlineHtml("<h1>Inline Report</h1>");

            (int fStatus, string fBody) = await host.SendAsync("GET " + fileRel + " HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");
            Assert.Equal(200, fStatus);
            Assert.Contains("DRC Summary", fBody);

            string tokenPrefix = fileRel.Substring(0, fileRel.LastIndexOf('/') + 1);
            (int cssStatus, string cssBody) = await host.SendAsync("GET " + tokenPrefix + "style.css HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");
            Assert.Equal(200, cssStatus);
            Assert.Contains("#f0f0f0", cssBody);

            (int iStatus, string iBody) = await host.SendAsync("GET " + inlineRel + " HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");
            Assert.Equal(200, iStatus);
            Assert.Contains("Inline Report", iBody);

            (int missingStatus, _) = await host.SendAsync("GET /views/unknown-token/index.html HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");
            Assert.Equal(404, missingStatus);

            Assert.NotEmpty(AgentMonkey.Core.Guides.AgentGuideCatalog.GetSections("all"));
            Assert.Single(AgentMonkey.Core.Guides.AgentGuideCatalog.GetSections("altium_monkey"));
            Assert.Equal("GND_POWER", AgentMonkey.Core.DesignObjects.SchematicHelpers.CanonicalPowerStyle("POWER_GROUND"));
            Assert.Equal("GOST_GND_EARTH", AgentMonkey.Core.DesignObjects.SchematicHelpers.CanonicalPowerStyle("eGOSTPowerGndEarth"));
        }
        finally
        {
            System.IO.Directory.Delete(tempDir, recursive: true);
        }
    }

    [Fact]
    public async Task Llms_txt_is_served_unauthenticated_on_loopback_with_port_substitution()
    {
        // 1. Built-in fallback when docsDirectory is not configured
        using (var fallbackHost = new TestServer())
        {
            (int status, string body) = await fallbackHost.SendAsync(
                "GET /llms.txt HTTP/1.1\r\nHost: 127.0.0.1:" + fallbackHost.Port + "\r\n\r\n");
            Assert.Equal(200, status);
            Assert.Contains("# Agent Monkey for Altium Designer", body);
            Assert.Contains("http://127.0.0.1:" + fallbackHost.Port + "/docs/guides/agent-tips.html", body);
            Assert.Contains("altium://refs/", body);

            (int postStatus, _) = await fallbackHost.SendAsync(
                "POST /llms.txt HTTP/1.1\r\nHost: 127.0.0.1:" + fallbackHost.Port + "\r\nContent-Length: 0\r\n\r\n");
            Assert.Equal(405, postStatus);
        }

        // 2. File-backed llms.txt from DocsDirectory with dynamic port rewrite
        string docsDir = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "am-llms-" + Guid.NewGuid().ToString("N"));
        System.IO.Directory.CreateDirectory(docsDir);
        try
        {
            System.IO.File.WriteAllText(
                System.IO.Path.Combine(docsDir, "llms.txt"),
                "# Agent Monkey\nDocs: http://127.0.0.1:8770/docs/index.html\n");
            using var host = new TestServer(docsDirectory: docsDir);
            (int status, string body) = await host.SendAsync(
                "GET /llms.txt HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");
            Assert.Equal(200, status);
            Assert.Contains("http://127.0.0.1:" + host.Port + "/docs/index.html", body);
        }
        finally
        {
            System.IO.Directory.Delete(docsDir, recursive: true);
        }
    }

    [Fact]
    public async Task DynamicViews_probe_accepts_extended_cross_probe_actions()
    {
        var captured = new List<AgentMonkey.Core.Http.ViewProbeRequest>();
        var views = new AgentMonkey.Core.Http.DynamicViewsRegistry((req, _) =>
        {
            captured.Add(req);
            return Task.FromResult(new AgentMonkey.Core.Http.ViewProbeResult(true, 200, "ok", "ok"));
        });

        string rel = views.RegisterInlineHtml("<html><body>Hi</body></html>", "Review", enableProbe: true);
        string token = AgentMonkey.Core.Http.DynamicViewsRegistry.ExtractToken(rel)!;
        var getResp = await views.HandleAsync(
            new AgentMonkey.Core.Http.HttpRequest("GET", rel, new Dictionary<string, string>(), Array.Empty<byte>()),
            (s, c, m) => new AgentMonkey.Core.Http.HttpResponse(s, Array.Empty<byte>()),
            CancellationToken.None);
        string html = Encoding.UTF8.GetString(getResp.Body);
        int nonceIdx = html.IndexOf("\"nonce\":\"", StringComparison.Ordinal);
        Assert.True(nonceIdx > 0);
        string nonce = html.Substring(nonceIdx + 9, 32);

        async Task PostViewProbeAsync(object payload)
        {
            byte[] bytes = JsonSerializer.SerializeToUtf8Bytes(payload);
            var req = new AgentMonkey.Core.Http.HttpRequest(
                "POST",
                "/views/" + token + "/probe",
                new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase)
                {
                    [AgentMonkey.Core.Http.DynamicViewsRegistry.NonceHeader] = nonce,
                },
                bytes);
            var resp = await views.HandleAsync(
                req,
                (s, c, m) => new AgentMonkey.Core.Http.HttpResponse(s, Encoding.UTF8.GetBytes(m)),
                CancellationToken.None);
            Assert.Equal(200, resp.Status);
        }

        await PostViewProbeAsync(new { action = "show_designator", designator = "R2", target_kind = "pcb" });
        await PostViewProbeAsync(new { action = "show_designators", designators = new[] { "U1", "C1", "C2" } });
        await PostViewProbeAsync(new { action = "show_pin", designator = "U14", pin = "12" });
        await PostViewProbeAsync(new { action = "show_library_item", library_path = "Parts.SchLib", library_item = "STM32", library_is_symbol = true });
        await PostViewProbeAsync(new { action = "focus_project", project_path = "Board.PrjPcb" });

        Assert.Equal(5, captured.Count);
        Assert.Equal("pcb", captured[0].TargetKind);
        Assert.Equal(new[] { "U1", "C1", "C2" }, captured[1].Designators);
        Assert.Equal("12", captured[2].Pin);
        Assert.Equal("STM32", captured[3].LibraryItem);
        Assert.Equal("Board.PrjPcb", captured[4].ProjectPath);
    }

    [Fact]
    public void ResolvePortSelection_distinguishes_default_from_explicit_port()
    {
        (int defPort, bool defExplicit) = AgentMonkeyServer.ResolvePortSelection(string.Empty);
        Assert.Equal(AgentMonkeyServer.DefaultPort, defPort);
        Assert.False(defExplicit);

        (int badPort, bool badExplicit) = AgentMonkeyServer.ResolvePortSelection("80");
        Assert.Equal(AgentMonkeyServer.DefaultPort, badPort);
        Assert.False(badExplicit);

        (int expPort, bool expExplicit) = AgentMonkeyServer.ResolvePortSelection("8770");
        Assert.Equal(8770, expPort);
        Assert.True(expExplicit);

        (int customPort, bool customExplicit) = AgentMonkeyServer.ResolvePortSelection(" 8812 ");
        Assert.Equal(8812, customPort);
        Assert.True(customExplicit);
    }

    [Fact]
    public void Multi_instance_fallback_binds_next_free_port_while_explicit_port_fails_cleanly()
    {
        var logs = new List<string>();
        using var second = new AgentMonkeyServer(new AgentMonkeyServerOptions(
            new ServerIdentity("2026.12.25.0", "26.12.2", 5001, DateTimeOffset.UtcNow),
            FakeOperations(),
            new UiWorkQueue(new FakeUiInvoker(), () => false),
            () => TestServer.Token,
            msg => logs.Add(msg))
        {
            Port = host.Port,
            AllowPortFallback = true,
            FallbackPortCount = 20,
        });
        second.Start();

        Assert.True(second.Port > host.Port && second.Port <= host.Port + 19, "Expected fallback port near " + host.Port + ", got " + second.Port);
        Assert.Contains(logs, line => line.Contains("was in use by another instance", StringComparison.Ordinal) && line.Contains(second.Port.ToString(System.Globalization.CultureInfo.InvariantCulture), StringComparison.Ordinal));

        // Explicit pinned port (AllowPortFallback = false) must NOT silently jump to another port.
        using var pinned = new AgentMonkeyServer(new AgentMonkeyServerOptions(
            new ServerIdentity("2026.12.25.0", "26.12.2", 5002, DateTimeOffset.UtcNow),
            FakeOperations(),
            new UiWorkQueue(new FakeUiInvoker(), () => false),
            () => TestServer.Token,
            _ => { })
        {
            Port = host.Port,
            AllowPortFallback = false,
        });
        PortInUseException pinnedEx = Assert.Throws<PortInUseException>(pinned.Start);
        Assert.Equal(host.Port, pinnedEx.Port);

        // Exhausted fallback range throws PortInUseException naming the range.
        using var exhausted = new AgentMonkeyServer(new AgentMonkeyServerOptions(
            new ServerIdentity("2026.12.25.0", "26.12.2", 5003, DateTimeOffset.UtcNow),
            FakeOperations(),
            new UiWorkQueue(new FakeUiInvoker(), () => false),
            () => TestServer.Token,
            _ => { })
        {
            Port = host.Port,
            AllowPortFallback = true,
            FallbackPortCount = second.Port - host.Port + 1,
        });
        // Occupy any gap ports between host.Port and second.Port (usually none; second.Port == host.Port + 1).
        if (second.Port == host.Port + 1)
        {
            PortInUseException rangeEx = Assert.Throws<PortInUseException>(exhausted.Start);
            Assert.Equal(host.Port, rangeEx.Port);
            Assert.Equal(second.Port, rangeEx.RangeEndPort);
            Assert.Contains(host.Port + "-" + second.Port, rangeEx.Message, StringComparison.Ordinal);
        }
    }

    [Fact]
    public void InstanceRegistry_writes_lists_prunes_dead_pids_and_removes_cleanly()
    {
        string tempDir = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "am-inst-reg-" + Guid.NewGuid().ToString("N"));
        try
        {
            var alivePids = new HashSet<int> { 1001, 1002 };
            var registry = new InstanceRegistry(tempDir, pid => alivePids.Contains(pid));

            var id1 = new ServerIdentity("2026.12.25.0", "26.12.2.8", 1001, new DateTimeOffset(2026, 12, 25, 10, 0, 0, TimeSpan.Zero));
            var id2 = new ServerIdentity("2026.12.25.0", "26.1.1.7", 1002, new DateTimeOffset(2026, 12, 25, 10, 5, 0, TimeSpan.Zero));
            var idDead = new ServerIdentity("2026.12.25.0", "24.10.1.45", 9999, new DateTimeOffset(2026, 12, 25, 9, 0, 0, TimeSpan.Zero));

            // Write a dead PID and a corrupt JSON file before registering live ones.
            System.IO.Directory.CreateDirectory(tempDir);
            System.IO.File.WriteAllText(System.IO.Path.Combine(tempDir, "9999.json"), "{\"pid\":9999,\"port\":8772,\"altium_version\":\"24.10.1.45\",\"extension_version\":\"2026.12.25.0\",\"started_at_utc\":\"2026-12-25T09:00:00.000Z\",\"mcp_url\":\"http://127.0.0.1:8772/mcp\"}");
            System.IO.File.WriteAllText(System.IO.Path.Combine(tempDir, "corrupt.json"), "{not-valid-json");

            string path2 = registry.Register(id2, 8771);
            string path1 = registry.Register(id1, 8770);
            Assert.True(System.IO.File.Exists(path1));
            Assert.True(System.IO.File.Exists(path2));
            Assert.False(System.IO.File.Exists(System.IO.Path.Combine(tempDir, "9999.json")));
            Assert.False(System.IO.File.Exists(System.IO.Path.Combine(tempDir, "corrupt.json")));

            IReadOnlyList<InstanceRegistration> listed = registry.ListActive();
            Assert.Equal(2, listed.Count);
            Assert.Equal(8770, listed[0].Port);
            Assert.Equal(1001, listed[0].Pid);
            Assert.Equal("http://127.0.0.1:8770/mcp", listed[0].McpUrl);
            Assert.Equal("26.12.2.8", listed[0].AltiumVersion);
            Assert.Equal(8771, listed[1].Port);
            Assert.Equal(1002, listed[1].Pid);

            // Simulate process 1002 exiting without cleanup -> ListActive prunes it.
            alivePids.Remove(1002);
            IReadOnlyList<InstanceRegistration> afterCrash = registry.ListActive(pruneStale: true);
            Assert.Single(afterCrash);
            Assert.Equal(1001, afterCrash[0].Pid);
            Assert.False(System.IO.File.Exists(path2));

            // Explicit Unregister removes 1001 cleanly.
            registry.Unregister(1001);
            Assert.False(System.IO.File.Exists(path1));
            Assert.Empty(registry.ListActive());
            _ = idDead;
        }
        finally
        {
            if (System.IO.Directory.Exists(tempDir))
            {
                System.IO.Directory.Delete(tempDir, recursive: true);
            }
        }
    }
}
