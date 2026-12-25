using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using AgentMonkey.Core.Activity;
using AgentMonkey.Core.Http;
using AgentMonkey.Core.Reports;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class ReportsAndActivityTests
{
    [Fact]
    public void ProjectReportsStore_SavesReportCreatesGitIgnoreAndListsNewestFirst()
    {
        string tempDir = Path.Combine(Path.GetTempPath(), "am-reports-test-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(tempDir);
        try
        {
            string fakeProject = Path.Combine(tempDir, "BoardA.PrjPcb");
            string first = ProjectReportsStore.SaveHtmlReport(fakeProject, "first.html", "First", "<html>1</html>");
            File.SetLastWriteTimeUtc(first, DateTime.UtcNow.AddMinutes(-5));
            string second = ProjectReportsStore.SaveHtmlReport(fakeProject, null, "Power Review!", "<html>2</html>");

            string gitIgnore = Path.Combine(tempDir, ".agent_monkey", ".gitignore");
            Assert.True(File.Exists(gitIgnore));
            Assert.Contains("*", File.ReadAllText(gitIgnore));

            Assert.Equal("power-review.html", Path.GetFileName(second));
            IReadOnlyList<SavedReportInfo> listed = ProjectReportsStore.ListReports(fakeProject);
            Assert.Equal(2, listed.Count);
            Assert.Equal("power-review.html", listed[0].FileName);
            Assert.Equal("first.html", listed[1].FileName);

            // Existing custom .gitignore is preserved.
            File.WriteAllText(gitIgnore, "# custom\n*.tmp\n");
            ProjectReportsStore.EnsureReportsDirectory(fakeProject);
            Assert.Contains("# custom", File.ReadAllText(gitIgnore));
        }
        finally
        {
            Directory.Delete(tempDir, recursive: true);
        }
    }

    [Theory]
    [InlineData("../escape.html")]
    [InlineData("sub/report.html")]
    [InlineData(@"sub\report.html")]
    [InlineData("...")]
    public void ProjectReportsStore_RejectsPathTraversalFileNames(string badName)
    {
        Assert.Throws<ArgumentException>(() => ProjectReportsStore.SanitizeReportFileName(badName, "Title"));
    }

    [Fact]
    public void ReportRenderer_RendersDesignReviewAndMultiboardWithStyleAndZeroSecrets()
    {
        using JsonDocument doc = JsonDocument.Parse("""
        {
          "template": "multiboard_system",
          "title": "Rack-A <Review>",
          "subtitle": "Cross-board net audit",
          "summary": "Found 1 alias mismatch.",
          "style": {
            "theme": "light",
            "font": "stroke",
            "accent_color": "#2b7de9",
            "custom_css": ".custom { color: red; }</style><script>alert(1)</script>"
          },
          "findings": [
            {
              "id": "F-01",
              "severity": "warning",
              "category": "I2C",
              "title": "Alias diff on I2C_SDA",
              "notes": "Board A uses I2C-SDA0 while Board B uses SYS-I2C-SDA.",
              "document_path": "C:\\proj\\main.SchDoc",
              "object_ids": ["U3"],
              "net_name": "I2C-SDA0"
            }
          ],
          "multiboard": {
            "modules": [
              { "designator": "M_BP", "title": "Backplane" },
              { "designator": "M_S1", "title": "Slot 1", "shared_source_group": "CARD_B" }
            ],
            "connections": [
              { "from_module": "M_BP", "to_module": "M_S1", "label": "J1-J2" }
            ],
            "system_nets": [
              { "system_net": "SYS_I2C_SDA", "board_aliases": ["I2C-SDA0", "SYS-I2C-SDA"], "has_alias_mismatch": true, "repeated_board_fanout": true }
            ],
            "hazards": ["C0 repeated board group CARD_B shares CardB.PrjPcb."]
          }
        }
        """);

        string html = ReportRenderer.Render(doc.RootElement);
        Assert.Contains("data-theme=\"light\"", html);
        Assert.Contains("data-font=\"stroke\"", html);
        Assert.Contains("--am-accent: #2b7de9;", html);
        Assert.Contains("Rack-A &lt;Review&gt;", html);
        Assert.Contains("<\\/style>", html);
        Assert.DoesNotContain("</style><script>alert(1)", html);
        Assert.Contains("data-probe-action=\"show_objects\"", html);
        Assert.Contains("data-probe-action=\"show_net\"", html);
        Assert.Contains("C0 repeated board group CARD_B", html);
        Assert.Contains("SYS_I2C_SDA", html);
        Assert.Contains(ReportRenderer.ProbeBootstrapMarker, html);
        Assert.DoesNotContain("window.__AGENT_MONKEY_PROBE__=", html);
    }

    [Fact]
    public async Task DynamicViewsRegistry_InjectsNonceAndEnforcesProbeSecurityAllowlist()
    {
        ViewProbeRequest? captured = null;
        var views = new DynamicViewsRegistry((req, _) =>
        {
            captured = req;
            return Task.FromResult(new ViewProbeResult(true, 200, "ok", "Focused " + req.Action));
        });

        string html = "<html><body>" + ReportRenderer.ProbeBootstrapMarker + "</body></html>";
        var assets = new Dictionary<string, byte[]>(StringComparer.Ordinal)
        {
            ["img/img-1.png"] = new byte[] { 0x89, 0x50, 0x4E, 0x47 },
        };
        string rel = views.RegisterInlineHtml(html, "Test Review", enableProbe: true, extraAssets: assets);
        string token = rel.Split('/')[2];

        static HttpResponse Err(int status, string code, string msg) =>
            new(status, Encoding.UTF8.GetBytes(code + ":" + msg));

        // 1. GET injects ephemeral probe bootstrap JSON
        HttpResponse getRes = await views.HandleAsync(new HttpRequest("GET", rel, new Dictionary<string, string>(), Array.Empty<byte>()), Err, CancellationToken.None);
        Assert.Equal(200, getRes.Status);
        string servedHtml = Encoding.UTF8.GetString(getRes.Body);
        Assert.DoesNotContain(ReportRenderer.ProbeBootstrapMarker, servedHtml);
        int start = servedHtml.IndexOf("window.__AGENT_MONKEY_PROBE__=", StringComparison.Ordinal);
        Assert.True(start >= 0);
        int jsonStart = servedHtml.IndexOf('{', start);
        int jsonEnd = servedHtml.IndexOf('}', jsonStart);
        using JsonDocument cfg = JsonDocument.Parse(servedHtml.Substring(jsonStart, jsonEnd - jsonStart + 1));
        string probeUrl = cfg.RootElement.GetProperty("url").GetString()!;
        string nonce = cfg.RootElement.GetProperty("nonce").GetString()!;
        Assert.Equal("/views/" + token + "/probe", probeUrl);
        Assert.Equal(32, nonce.Length);

        // 2. Extra image asset served cleanly
        HttpResponse imgRes = await views.HandleAsync(new HttpRequest("GET", "/views/" + token + "/img/img-1.png", new Dictionary<string, string>(), Array.Empty<byte>()), Err, CancellationToken.None);
        Assert.Equal(200, imgRes.Status);
        Assert.Equal("image/png", imgRes.ContentType);

        // 3. Probe refuses missing / bad nonce
        byte[] okPayload = Encoding.UTF8.GetBytes("""{"action":"show_objects","document_path":"C:\\p\\a.SchDoc","object_ids":["U1"]}""");
        HttpResponse noNonce = await views.HandleAsync(new HttpRequest("POST", probeUrl, new Dictionary<string, string>(), okPayload), Err, CancellationToken.None);
        Assert.Equal(403, noNonce.Status);

        HttpResponse badNonce = await views.HandleAsync(new HttpRequest("POST", probeUrl, new Dictionary<string, string> { [DynamicViewsRegistry.NonceHeader] = "deadbeef" }, okPayload), Err, CancellationToken.None);
        Assert.Equal(403, badNonce.Status);

        // 4. Probe refuses non-allowlisted action even with valid nonce
        byte[] badAction = Encoding.UTF8.GetBytes("""{"action":"delete_objects","document_path":"C:\\p\\a.SchDoc","object_ids":["U1"]}""");
        HttpResponse forbidden = await views.HandleAsync(new HttpRequest("POST", probeUrl, new Dictionary<string, string> { [DynamicViewsRegistry.NonceHeader] = nonce }, badAction), Err, CancellationToken.None);
        Assert.Equal(403, forbidden.Status);

        // 5. Probe succeeds with valid nonce and allowlisted action
        HttpResponse okRes = await views.HandleAsync(new HttpRequest("POST", probeUrl, new Dictionary<string, string> { [DynamicViewsRegistry.NonceHeader] = nonce }, okPayload), Err, CancellationToken.None);
        Assert.Equal(200, okRes.Status);
        Assert.NotNull(captured);
        Assert.Equal("show_objects", captured!.Action);
        Assert.Single(captured.ObjectIds, "U1");
    }

    [Fact]
    public void ActivityLogStore_EnforcesRingBufferAndRecordsOperationsAndMessages()
    {
        var store = new ActivityLogStore(capacity: 3);
        int changeCount = 0;
        store.Changed += () => changeCount++;

        store.RecordOperation("get_session", 12, 200);
        store.RecordOperation("update_objects", 45, 409, "expect_mismatch", "Value changed.");
        store.AddMessage("success", "DRC clean", "0 violations found.", "review-agent");
        store.AddMessage("error", "Missing footprint", "U9 footprint missing.", "review-agent");

        Assert.Equal(3, store.Count);
        Assert.Equal(4, changeCount);

        IReadOnlyList<ActivityEntry> snap = store.Snapshot();
        Assert.Equal(3, snap.Count);
        Assert.Equal("Missing footprint", snap[0].Title);
        Assert.Equal("error", snap[0].Level);
        Assert.Equal("message", snap[0].Kind);
        Assert.Equal("DRC clean", snap[1].Title);
        Assert.Equal("warning", snap[2].Level);
        Assert.Equal("refused", snap[2].Status);

        store.Clear();
        Assert.Equal(0, store.Count);
        Assert.Equal(5, changeCount);
    }

    [Fact]
    public async Task DynamicViews_InteractiveSubmitAndOffUiLongPoll_WorksWithoutBlockingUiThread()
    {
        using var host = new TestServer();
        string rel = host.Server.Views.RegisterInlineHtml(
            "<!DOCTYPE html><html><body><canvas id='board'></canvas></body></html>",
            "Board Zones",
            enableProbe: true);
        string token = DynamicViewsRegistry.ExtractToken(rel)!;
        Assert.False(string.IsNullOrWhiteSpace(token));

        // 1. Fetch HTML and confirm window.agentMonkey bootstrap + ephemeral nonce were injected automatically.
        (int getStatus, string html) = await host.SendAsync(
            "GET " + rel + " HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port + "\r\n\r\n");
        Assert.Equal(200, getStatus);
        Assert.Contains("window.agentMonkey=", html);
        Assert.Contains("/views/" + token + "/submit", html);

        var nonceMatch = System.Text.RegularExpressions.Regex.Match(html, "\"nonce\":\"([a-f0-9]+)\"");
        Assert.True(nonceMatch.Success);
        string nonce = nonceMatch.Groups[1].Value;

        // 2. Reject submission without valid nonce.
        string badBody = "{\"event\":\"zones\",\"payload\":{\"ok\":true}}";
        (int badStatus, string badResp) = await host.SendAsync(
            "POST /views/" + token + "/submit HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port +
            "\r\nContent-Type: application/json\r\nX-View-Nonce: wrong\r\nContent-Length: " +
            System.Text.Encoding.UTF8.GetByteCount(badBody) + "\r\n\r\n" + badBody);
        Assert.Equal(403, badStatus);
        Assert.Contains("invalid_view_nonce", badResp);

        // 3. Hold the UI thread completely and verify get_webview_responses long-polls & wakes off-UI!
        host.Invoker.Hold();
        try
        {
            Task<(int Status, string Body)> waitTask = host.PostAsync(
                "get_webview_responses",
                "{\"view_token\":\"" + token + "\",\"since_sequence\":0,\"wait_ms\":5000,\"clear\":true}");

            await Task.Delay(80);
            string submitBody = "{\"event\":\"placement_zones\",\"payload\":{\"zones\":[{\"name\":\"MCU\",\"x\":10,\"y\":20}]}}";
            (int subStatus, string subResp) = await host.SendAsync(
                "POST /views/" + token + "/submit HTTP/1.1\r\nHost: 127.0.0.1:" + host.Port +
                "\r\nOrigin: http://127.0.0.1:" + host.Port +
                "\r\nContent-Type: application/json\r\nX-View-Nonce: " + nonce +
                "\r\nContent-Length: " + System.Text.Encoding.UTF8.GetByteCount(submitBody) + "\r\n\r\n" + submitBody);
            Assert.Equal(200, subStatus);
            Assert.Contains("\"sequence\":1", subResp);

            (int respStatus, string respBody) = await waitTask;
            Assert.Equal(200, respStatus);
            Assert.Equal(0, host.Invoker.Started);
            using JsonDocument doc = JsonDocument.Parse(respBody);
            Assert.False(doc.RootElement.GetProperty("timed_out").GetBoolean());
            Assert.Equal(1, doc.RootElement.GetProperty("latest_sequence").GetInt32());
            JsonElement first = doc.RootElement.GetProperty("responses")[0];
            Assert.Equal("placement_zones", first.GetProperty("event").GetString());
            Assert.Equal("MCU", first.GetProperty("payload").GetProperty("zones")[0].GetProperty("name").GetString());
        }
        finally
        {
            host.Invoker.Release();
        }
    }
}
