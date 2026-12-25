using System;
using System.Collections.Generic;
using System.IO;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using AgentMonkey.Core.Http;
using AgentMonkey.Core.Terminal;
using Xunit;

namespace AgentMonkey.Core.Tests;

public sealed class TerminalTests
{
    [Fact]
    public void Rfc6455_websocket_accept_key_matches_spec_vector()
    {
        // RFC 6455 §1.3 official test vector
        string accept = WebSocketHandshake.ComputeAcceptKey("dGhlIHNhbXBsZSBub25jZQ==");
        Assert.Equal("s3pPLMBiTxaQ9kYGzzhZRbK+xOo=", accept);
        Assert.True(WebSocketHandshake.IsValidKey("dGhlIHNhbXBsZSBub25jZQ=="));
        Assert.False(WebSocketHandshake.IsValidKey("not-base64!!!"));
        Assert.False(WebSocketHandshake.IsValidKey(Convert.ToBase64String(new byte[8])));
    }

    [Fact]
    public void Orientation_prompt_includes_context_endpoints_and_safety_guidance()
    {
        var context = new TerminalContextSnapshot(
            HostVersion: "26.12.2.8",
            ProjectPath: @"C:\work\sensor\SensorBoard.PrjPcb",
            DocumentPath: @"C:\work\sensor\Power.SchDoc",
            DocumentKind: "SCH",
            SelectionCount: 4,
            Theme: "dark",
            Endpoints: new[]
            {
                new DetectedMcpEndpoint("agent-monkey", "http://127.0.0.1:8770/mcp"),
                new DetectedMcpEndpoint("companion-bridge", "http://127.0.0.1:8762/mcp"),
            });

        string prompt = TerminalCliCatalog.BuildOrientationPrompt(context);

        Assert.Contains("Altium Designer 26.12.2.8", prompt);
        Assert.Contains(@"SensorBoard.PrjPcb", prompt);
        Assert.Contains(@"Power.SchDoc (SCH)", prompt);
        Assert.Contains("4 objects", prompt);
        Assert.Contains("agent-monkey at http://127.0.0.1:8770/mcp", prompt);
        Assert.Contains("companion-bridge at http://127.0.0.1:8762/mcp", prompt);
        Assert.Contains("live Altium MCP tools", prompt);
        Assert.Contains("evaluate_impedance", prompt);
        Assert.Contains("manage_layer_stack", prompt);
        Assert.Contains("first principles", prompt);
        Assert.Contains("open_report", prompt);
        Assert.Contains("altium://sch/R2", prompt);
        Assert.Contains(".MbaDoc", prompt);
        Assert.Contains("dry_run: true", prompt);
        Assert.Contains("never silently save", prompt, StringComparison.OrdinalIgnoreCase);
    }

    [Fact]
    public void Companion_health_parser_reads_generic_application_and_enforces_loopback()
    {
        DetectedMcpEndpoint? valid = TerminalCliCatalog.ParseCompanionHealthJson(
            "{\"application\":\"local-tools\",\"base_url\":\"http://127.0.0.1:8762\"}",
            8762);
        Assert.NotNull(valid);
        Assert.Equal("local-tools", valid!.Name);
        Assert.Equal("http://127.0.0.1:8762/mcp", valid.Url);

        // Non-loopback base_url must fall back to 127.0.0.1:<port>
        DetectedMcpEndpoint? remote = TerminalCliCatalog.ParseCompanionHealthJson(
            "{\"application\":\"other\",\"base_url\":\"https://evil.example/api\"}",
            8762);
        Assert.NotNull(remote);
        Assert.Equal("http://127.0.0.1:8762/mcp", remote!.Url);
    }

    [Fact]
    public void Cli_argument_builder_applies_verified_flags_for_each_cli()
    {
        var context = new TerminalContextSnapshot(
            "26.12.2.8",
            @"C:\work\Demo.PrjPcb",
            @"C:\work\Main.SchDoc",
            "SCH",
            1,
            "dark",
            new[] { new DetectedMcpEndpoint("agent-monkey", "http://127.0.0.1:8770/mcp") });
        string cwd = Path.GetTempPath();

        // agy
        TerminalLaunchCommand agyPlain = TerminalCliCatalog.BuildLaunchCommand("agy", @"C:\tools\agy.exe", cwd, autoContext: false, yolo: false, context);
        Assert.DoesNotContain("--dangerously-skip-permissions", agyPlain.CommandLine);
        Assert.DoesNotContain("--prompt-interactive", agyPlain.CommandLine);
        Assert.DoesNotContain("[yolo]", agyPlain.DisplaySummary);

        TerminalLaunchCommand agyFull = TerminalCliCatalog.BuildLaunchCommand("agy", @"C:\tools\agy.exe", cwd, autoContext: true, yolo: true, context);
        Assert.Contains("--dangerously-skip-permissions", agyFull.CommandLine);
        Assert.Contains("--prompt-interactive", agyFull.CommandLine);
        Assert.Contains("Demo.PrjPcb", agyFull.CommandLine);
        Assert.Contains("[yolo]", agyFull.DisplaySummary);

        // claude
        TerminalLaunchCommand claudePlain = TerminalCliCatalog.BuildLaunchCommand("claude", @"C:\tools\claude.exe", cwd, autoContext: false, yolo: false, context);
        Assert.DoesNotContain("--append-system-prompt", claudePlain.CommandLine);
        Assert.DoesNotContain(TerminalCliCatalog.DefaultClaudeKickoffPrompt, claudePlain.CommandLine);

        TerminalLaunchCommand claudeCtx = TerminalCliCatalog.BuildLaunchCommand("claude", @"C:\tools\claude.exe", cwd, autoContext: true, yolo: false, context);
        Assert.DoesNotContain("--dangerously-skip-permissions", claudeCtx.CommandLine);
        Assert.Contains("--append-system-prompt", claudeCtx.CommandLine);
        Assert.Contains(TerminalCliCatalog.DefaultClaudeKickoffPrompt, claudeCtx.CommandLine);

        TerminalLaunchCommand claudeYolo = TerminalCliCatalog.BuildLaunchCommand("claude", @"C:\tools\claude.exe", cwd, autoContext: true, yolo: true, context);
        Assert.Contains("--dangerously-skip-permissions", claudeYolo.CommandLine);
        Assert.Contains("--append-system-prompt", claudeYolo.CommandLine);
        Assert.Contains(TerminalCliCatalog.DefaultClaudeKickoffPrompt, claudeYolo.CommandLine);
        Assert.Contains("[yolo]", claudeYolo.DisplaySummary);

        // codex
        TerminalLaunchCommand codexPlain = TerminalCliCatalog.BuildLaunchCommand("codex", @"C:\tools\codex.exe", cwd, autoContext: false, yolo: false, context);
        Assert.DoesNotContain("--yolo", codexPlain.CommandLine);

        TerminalLaunchCommand codexFull = TerminalCliCatalog.BuildLaunchCommand("codex", @"C:\tools\codex.exe", cwd, autoContext: true, yolo: true, context);
        Assert.Contains("--yolo", codexFull.CommandLine);
        Assert.Contains("Demo.PrjPcb", codexFull.CommandLine);
        Assert.Contains("[yolo]", codexFull.DisplaySummary);

        // shell
        TerminalLaunchCommand shell = TerminalCliCatalog.BuildLaunchCommand("shell", @"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe", cwd, autoContext: true, yolo: true, context);
        Assert.Contains("-NoLogo", shell.CommandLine);
        Assert.DoesNotContain("--dangerously", shell.CommandLine);
        Assert.DoesNotContain("--yolo", shell.CommandLine);
        Assert.DoesNotContain("[yolo]", shell.DisplaySummary);

        // Default system prompt stays within persisted customization budget
        Assert.True(
            TerminalCliCatalog.DefaultSystemPrompt.Length <= TerminalPromptStore.MaxCustomPromptLength,
            $"DefaultSystemPrompt length {TerminalCliCatalog.DefaultSystemPrompt.Length} exceeds {TerminalPromptStore.MaxCustomPromptLength}.");
    }

    [Fact]
    public void Windows_argument_quoting_handles_spaces_quotes_and_trailing_backslashes()
    {
        Assert.Equal("plain", TerminalCliCatalog.QuoteWindowsArgument("plain"));
        Assert.Equal("\"hello world\"", TerminalCliCatalog.QuoteWindowsArgument("hello world"));
        Assert.Equal("\"say \\\"hi\\\"\"", TerminalCliCatalog.QuoteWindowsArgument("say \"hi\""));
        Assert.Equal("\"C:\\path with space\\\\\"", TerminalCliCatalog.QuoteWindowsArgument(@"C:\path with space\"));
    }

    [Fact]
    public async Task Terminal_page_and_vendored_xterm_assets_serve_with_strict_csp()
    {
        using var host = new TestServer();
        string token = host.Server.Terminal.PageToken;

        string rawReq =
            "GET /terminal/" + token + "/index.html HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n\r\n";
        (int status, string body) = await host.SendAsync(rawReq);
        Assert.Equal(200, status);
        Assert.Contains("Agent Terminal", body);
        Assert.Contains("id=\"tab-bar\"", body);
        Assert.Contains("id=\"term-panes\"", body);
        Assert.Contains("id=\"opt-yolo\" checked", body);
        Assert.Contains("<span>Yolo</span>", body);
        Assert.Contains("am-term-yolo", body);
        Assert.DoesNotContain("opt-skip-perms", body);
        Assert.DoesNotContain("skip_perms", body);
        Assert.Contains("id=\"btn-clear\"", body);
        Assert.Contains("id=\"btn-font-dec\"", body);
        Assert.Contains("id=\"btn-font-inc\"", body);
        Assert.Contains("active.cliId === \"shell\"", body);
        Assert.Contains("am-term-font-size", body);
        Assert.Contains("am-term-context", body);
        Assert.DoesNotContain("id=\"btn-popout\"", body);
        Assert.DoesNotContain(">Pop Out<", body);
        Assert.DoesNotContain("Open Window", body);
        Assert.Contains("/assets/xterm.min.js", body);
        Assert.Contains("/assets/addon-fit.min.js", body);
        Assert.Contains("/assets/xterm.css", body);
        Assert.DoesNotContain("cdn.", body, StringComparison.OrdinalIgnoreCase);

        foreach (string asset in new[] { "xterm.min.js", "addon-fit.min.js", "xterm.css" })
        {
            (int assetStatus, string assetBody) = await host.SendAsync(
                "GET /terminal/" + token + "/assets/" + asset + " HTTP/1.1\r\n" +
                "Host: 127.0.0.1:" + host.Port + "\r\n\r\n");
            Assert.Equal(200, assetStatus);
            Assert.True(assetBody.Length > 500, asset + " should be served non-empty.");
        }

        string csp = TerminalHtmlRenderer.BuildContentSecurityPolicy(host.Port);
        Assert.Contains("default-src 'self' 'unsafe-inline'", csp);
        Assert.Contains("connect-src ws://127.0.0.1:" + host.Port + " http://127.0.0.1:" + host.Port, csp);
        Assert.Contains("object-src 'none'", csp);
        Assert.Contains("frame-ancestors 'none'", csp);
    }

    [Fact]
    public async Task ConPty_smoke_test_runs_command_captures_output_and_exits_cleanly()
    {
        if (!OperatingSystem.IsWindows())
        {
            return;
        }

        using ConPtyProcess pty = ConPtyProcess.Start(
            "cmd.exe /c echo hello-conpty",
            Path.GetTempPath(),
            cols: 80,
            rows: 24);

        var output = new StringBuilder();
        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        Task readTask = pty.ReadOutputLoopAsync((bytes, count) =>
        {
            lock (output)
            {
                output.Append(Encoding.UTF8.GetString(bytes, 0, count));
            }

            return Task.CompletedTask;
        }, cts.Token);

        await Task.WhenAll(readTask, pty.ExitedTask).WaitAsync(TimeSpan.FromSeconds(10));
        Assert.Equal(0, await pty.ExitedTask);
        Assert.Contains("hello-conpty", output.ToString());
    }

    [Fact]
    public async Task WebSocket_upgrade_enforces_cswsh_security_exclusive_client_and_streams_conpty()
    {
        if (!OperatingSystem.IsWindows())
        {
            return;
        }

        using var host = new TestServer();
        (string sessionId, string nonce) = host.Server.Terminal.CreateDirectSessionForTest(
            "cmd.exe /k echo ws-pty-ready",
            Path.GetTempPath());

        string wsPath = "/terminal/" + sessionId + "/ws";
        string key = "dGhlIHNhbXBsZSBub25jZQ==";

        // 1. Missing Origin -> 403 bad_origin
        (int missingOriginStatus, string missingOriginBody) = await host.SendAsync(
            "GET " + wsPath + " HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "Upgrade: websocket\r\n" +
            "Connection: Upgrade\r\n" +
            "Sec-WebSocket-Key: " + key + "\r\n" +
            "Sec-WebSocket-Version: 13\r\n" +
            "Sec-WebSocket-Protocol: am-pty, nonce." + nonce + "\r\n\r\n");
        Assert.Equal(403, missingOriginStatus);
        Assert.Equal("bad_origin", TestServer.Code(missingOriginBody));

        // 2. Wrong Origin -> 403 bad_origin
        (int wrongOriginStatus, string wrongOriginBody) = await host.SendAsync(
            "GET " + wsPath + " HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "Origin: http://evil.example\r\n" +
            "Upgrade: websocket\r\n" +
            "Connection: Upgrade\r\n" +
            "Sec-WebSocket-Key: " + key + "\r\n" +
            "Sec-WebSocket-Version: 13\r\n" +
            "Sec-WebSocket-Protocol: am-pty, nonce." + nonce + "\r\n\r\n");
        Assert.Equal(403, wrongOriginStatus);
        Assert.Equal("bad_origin", TestServer.Code(wrongOriginBody));

        // 3. Wrong nonce subprotocol -> 403 invalid_session_nonce
        (int wrongNonceStatus, string wrongNonceBody) = await host.SendAsync(
            "GET " + wsPath + " HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "Origin: http://127.0.0.1:" + host.Port + "\r\n" +
            "Upgrade: websocket\r\n" +
            "Connection: Upgrade\r\n" +
            "Sec-WebSocket-Key: " + key + "\r\n" +
            "Sec-WebSocket-Version: 13\r\n" +
            "Sec-WebSocket-Protocol: am-pty, nonce.00000000000000000000000000000000\r\n\r\n");
        Assert.Equal(403, wrongNonceStatus);
        Assert.Equal("invalid_session_nonce", TestServer.Code(wrongNonceBody));

        // 4. Missing subprotocol -> 403 invalid_subprotocol
        (int missingProtoStatus, string missingProtoBody) = await host.SendAsync(
            "GET " + wsPath + " HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "Origin: http://127.0.0.1:" + host.Port + "\r\n" +
            "Upgrade: websocket\r\n" +
            "Connection: Upgrade\r\n" +
            "Sec-WebSocket-Key: " + key + "\r\n" +
            "Sec-WebSocket-Version: 13\r\n\r\n");
        Assert.Equal(403, missingProtoStatus);
        Assert.Equal("invalid_subprotocol", TestServer.Code(missingProtoBody));

        // 5. Valid upgrade with real ClientWebSocket negotiates ONLY "am-pty"
        using var client = new ClientWebSocket();
        client.Options.SetRequestHeader("Origin", "http://127.0.0.1:" + host.Port);
        client.Options.AddSubProtocol("am-pty");
        client.Options.AddSubProtocol("nonce." + nonce);

        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        await client.ConnectAsync(new Uri("ws://127.0.0.1:" + host.Port + wsPath), cts.Token);
        Assert.Equal(WebSocketState.Open, client.State);
        Assert.Equal("am-pty", client.SubProtocol);

        // 6. Single-client exclusive attachment: second connection to same session is rejected (409)
        (int secondStatus, string secondBody) = await host.SendAsync(
            "GET " + wsPath + " HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "Origin: http://127.0.0.1:" + host.Port + "\r\n" +
            "Upgrade: websocket\r\n" +
            "Connection: Upgrade\r\n" +
            "Sec-WebSocket-Key: " + key + "\r\n" +
            "Sec-WebSocket-Version: 13\r\n" +
            "Sec-WebSocket-Protocol: am-pty, nonce." + nonce + "\r\n\r\n");
        Assert.Equal(409, secondStatus);
        Assert.Equal("session_already_attached", TestServer.Code(secondBody));

        // 7. Send interactive command and exit, verifying binary PTY output + JSON exit event
        byte[] cmdMsg = Encoding.UTF8.GetBytes(JsonSerializer.Serialize(new { type = "input", data = "echo ws-roundtrip-ok & exit 0\r\n" }));
        await client.SendAsync(new ArraySegment<byte>(cmdMsg), WebSocketMessageType.Text, endOfMessage: true, cts.Token);

        var receivedText = new StringBuilder();
        bool sawExit = false;
        byte[] recvBuf = new byte[4096];
        while (!sawExit && !cts.IsCancellationRequested)
        {
            WebSocketReceiveResult r = await client.ReceiveAsync(new ArraySegment<byte>(recvBuf), cts.Token);
            if (r.MessageType == WebSocketMessageType.Close)
            {
                break;
            }

            string chunk = Encoding.UTF8.GetString(recvBuf, 0, r.Count);
            if (r.MessageType == WebSocketMessageType.Binary)
            {
                receivedText.Append(chunk);
            }
            else if (r.MessageType == WebSocketMessageType.Text && chunk.Contains("\"type\":\"exit\"", StringComparison.Ordinal))
            {
                sawExit = true;
            }
        }

        Assert.True(sawExit, "Expected JSON exit event from ConPTY session.");
        Assert.Contains("ws-roundtrip-ok", receivedText.ToString());
    }

    [Fact]
    public void Orientation_prompt_includes_other_open_workspace_projects_and_custom_system_prompt()
    {
        var context = new TerminalContextSnapshot(
            HostVersion: "26.12.2.8",
            ProjectPath: @"C:\work\main\ControlBoard.PrjPcb",
            DocumentPath: @"C:\work\main\Power.SchDoc",
            DocumentKind: "SCH",
            SelectionCount: 2,
            Theme: "dark",
            Endpoints: new[] { new DetectedMcpEndpoint("agent-monkey", "http://127.0.0.1:8770/mcp") },
            OpenProjects: new[]
            {
                @"C:\work\main\ControlBoard.PrjPcb",
                @"C:\work\backplane\Backplane.PrjPcb",
                @"C:\work\system\System.PrjMbd",
            });

        string prompt = TerminalCliCatalog.BuildOrientationPrompt(context, "Always review DRC clearance rules first.");

        Assert.Contains(@"Active project: C:\work\main\ControlBoard.PrjPcb.", prompt);
        Assert.Contains(@"Other open projects in workspace: C:\work\backplane\Backplane.PrjPcb, C:\work\system\System.PrjMbd.", prompt);
        Assert.Contains("Always review DRC clearance rules first.", prompt);
        Assert.DoesNotContain(TerminalCliCatalog.DefaultSystemPrompt, prompt);

        // Focused project should not be repeated inside "Other open projects in workspace".
        int firstOccurrence = prompt.IndexOf("ControlBoard.PrjPcb", StringComparison.OrdinalIgnoreCase);
        int secondOccurrence = prompt.IndexOf("ControlBoard.PrjPcb", firstOccurrence + 1, StringComparison.OrdinalIgnoreCase);
        Assert.Equal(-1, secondOccurrence);
    }

    [Fact]
    public async Task Terminal_prompt_endpoint_persists_custom_prompt_and_status_reports_open_projects()
    {
        string tempSettings = Path.Combine(Path.GetTempPath(), "am-prompt-test-" + Guid.NewGuid().ToString("N") + ".json");
        try
        {
            var snapshot = new TerminalContextSnapshot(
                HostVersion: "26.12.2.8",
                ProjectPath: @"C:\work\alpha\Alpha.PrjPcb",
                DocumentPath: @"C:\work\alpha\Top.SchDoc",
                DocumentKind: "SCH",
                SelectionCount: 0,
                Theme: "dark",
                Endpoints: Array.Empty<DetectedMcpEndpoint>(),
                OpenProjects: new[]
                {
                    @"C:\work\alpha\Alpha.PrjPcb",
                    @"C:\work\beta\Beta.PrjPcb",
                });

            using var host = new TestServer(
                terminalSettingsPath: tempSettings,
                terminalContext: _ => Task.FromResult(snapshot));
            string token = host.Server.Terminal.PageToken;
            string nonce = host.Server.Terminal.ControlNonce;

            // Save custom prompt via POST /terminal/<token>/prompt
            string saveJson = JsonSerializer.Serialize(new { system_prompt = "Prefer concise tables and always check power nets." });
            (int saveStatus, string saveBody) = await host.SendAsync(
                "POST /terminal/" + token + "/prompt HTTP/1.1\r\n" +
                "Host: 127.0.0.1:" + host.Port + "\r\n" +
                "Origin: http://127.0.0.1:" + host.Port + "\r\n" +
                "X-Terminal-Nonce: " + nonce + "\r\n" +
                "Content-Type: application/json\r\n" +
                "Content-Length: " + Encoding.UTF8.GetByteCount(saveJson) + "\r\n\r\n" +
                saveJson);
            Assert.Equal(200, saveStatus);
            Assert.Contains("Prefer concise tables and always check power nets.", saveBody);

            // Verify GET /status returns saved custom prompt and both open projects
            (int statusCode, string statusBody) = await host.SendAsync(
                "GET /terminal/" + token + "/status HTTP/1.1\r\n" +
                "Host: 127.0.0.1:" + host.Port + "\r\n" +
                "X-Terminal-Nonce: " + nonce + "\r\n\r\n");
            Assert.Equal(200, statusCode);
            using (JsonDocument statusDoc = JsonDocument.Parse(statusBody))
            {
                JsonElement root = statusDoc.RootElement;
                Assert.True(root.GetProperty("prompt").GetProperty("is_custom").GetBoolean());
                Assert.Equal(
                    "Prefer concise tables and always check power nets.",
                    root.GetProperty("prompt").GetProperty("effective_system_prompt").GetString());
                Assert.Contains("Beta.PrjPcb", root.GetProperty("prompt").GetProperty("full_prompt_preview").GetString());
                Assert.Equal(2, root.GetProperty("context").GetProperty("open_projects").GetArrayLength());
            }

            // Reset back to default
            string resetJson = "{\"reset\":true}";
            (int resetStatus, string resetBody) = await host.SendAsync(
                "POST /terminal/" + token + "/prompt HTTP/1.1\r\n" +
                "Host: 127.0.0.1:" + host.Port + "\r\n" +
                "Origin: http://127.0.0.1:" + host.Port + "\r\n" +
                "X-Terminal-Nonce: " + nonce + "\r\n" +
                "Content-Type: application/json\r\n" +
                "Content-Length: " + Encoding.UTF8.GetByteCount(resetJson) + "\r\n\r\n" +
                resetJson);
            Assert.Equal(200, resetStatus);
            using (JsonDocument resetDoc = JsonDocument.Parse(resetBody))
            {
                Assert.False(resetDoc.RootElement.GetProperty("prompt").GetProperty("is_custom").GetBoolean());
                Assert.Equal(
                    TerminalCliCatalog.DefaultSystemPrompt,
                    resetDoc.RootElement.GetProperty("prompt").GetProperty("effective_system_prompt").GetString());
            }
        }
        finally
        {
            try
            {
                if (File.Exists(tempSettings))
                {
                    File.Delete(tempSettings);
                }
            }
            catch
            {
            }
        }
    }

    [Fact]
    public async Task Multiple_concurrent_terminal_sessions_run_and_stop_independently()
    {
        if (!OperatingSystem.IsWindows())
        {
            return;
        }

        using var host = new TestServer();
        (string firstId, _) = host.Server.Terminal.CreateDirectSessionForTest("cmd.exe /k echo tab-one", Path.GetTempPath());
        (string secondId, _) = host.Server.Terminal.CreateDirectSessionForTest("cmd.exe /k echo tab-two", Path.GetTempPath());

        Assert.Equal(2, host.Server.Terminal.ActiveSessionCount);

        string token = host.Server.Terminal.PageToken;
        string nonce = host.Server.Terminal.ControlNonce;
        (int stopStatus, _) = await host.SendAsync(
            "POST /terminal/" + token + "/sessions/" + firstId + "/stop HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "Origin: http://127.0.0.1:" + host.Port + "\r\n" +
            "X-Terminal-Nonce: " + nonce + "\r\n" +
            "Content-Length: 0\r\n\r\n");

        Assert.Equal(200, stopStatus);
        Assert.Equal(1, host.Server.Terminal.ActiveSessionCount);

        (int getSecondStatus, string secondBody) = await host.SendAsync(
            "GET /terminal/" + token + "/sessions/" + secondId + " HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "X-Terminal-Nonce: " + nonce + "\r\n\r\n");

        Assert.Equal(200, getSecondStatus);
        Assert.Contains(secondId, secondBody);
    }

    [Fact]
    public void OperationRunner_SummarizeInputForLog_captures_target_and_omits_secrets()
    {
        byte[] json = Encoding.UTF8.GetBytes(JsonSerializer.Serialize(new
        {
            document_path = @"D:\prj\rack\Assembly.MbaDoc",
            action = "update_all_parts",
            dry_run = true,
            token = "super-secret-value",
            objects = new[] { new { kind = "part" }, new { kind = "mate" } },
        }));

        string summary = AgentMonkey.Core.Operations.OperationRunner.SummarizeInputForLog(json);

        Assert.Contains("document_path=Assembly.MbaDoc", summary);
        Assert.Contains("action=update_all_parts", summary);
        Assert.Contains("dry_run=true", summary);
        Assert.Contains("objects=2", summary);
        Assert.DoesNotContain("super-secret-value", summary);
        Assert.DoesNotContain("token", summary);
    }

    [Fact]
    public async Task Terminal_probe_endpoint_dispatches_designator_and_net_cross_probes()
    {
        TerminalProbeRequest? captured = null;
        using var host = new TestServer(
            terminalProbe: (req, _) =>
            {
                captured = req;
                return Task.FromResult(new TerminalProbeResult(true, "Zoomed to " + req.Designator + " on Power.SchDoc", @"C:\work\Power.SchDoc"));
            });

        string token = host.Server.Terminal.PageToken;
        string nonce = host.Server.Terminal.ControlNonce;

        // Verify rendered terminal page registers the Altium link provider.
        (int pageStatus, string pageBody) = await host.SendAsync(
            "GET /terminal/" + token + "/index.html HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n\r\n");
        Assert.Equal(200, pageStatus);
        Assert.Contains("registerLinkProvider", pageBody);

        string payload = JsonSerializer.Serialize(new { designator = "R2" });
        (int probeStatus, string probeBody) = await host.SendAsync(
            "POST /terminal/" + token + "/probe HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "Origin: http://127.0.0.1:" + host.Port + "\r\n" +
            "X-Terminal-Nonce: " + nonce + "\r\n" +
            "Content-Type: application/json\r\n" +
            "Content-Length: " + Encoding.UTF8.GetByteCount(payload) + "\r\n\r\n" +
            payload);

        Assert.Equal(200, probeStatus);
        Assert.NotNull(captured);
        Assert.Equal("R2", captured!.Designator);
        Assert.Contains("Zoomed to R2 on Power.SchDoc", probeBody);
    }

    [Fact]
    public async Task Terminal_probe_endpoint_dispatches_extended_live_link_targets()
    {
        var received = new List<TerminalProbeRequest>();
        using var host = new TestServer(
            terminalProbe: (req, _) =>
            {
                received.Add(req);
                return Task.FromResult(new TerminalProbeResult(true, "ok"));
            });

        string token = host.Server.Terminal.PageToken;
        string nonce = host.Server.Terminal.ControlNonce;

        async Task PostProbeAsync(object body)
        {
            string json = JsonSerializer.Serialize(body);
            (int status, _) = await host.SendAsync(
                "POST /terminal/" + token + "/probe HTTP/1.1\r\n" +
                "Host: 127.0.0.1:" + host.Port + "\r\n" +
                "Origin: http://127.0.0.1:" + host.Port + "\r\n" +
                "X-Terminal-Nonce: " + nonce + "\r\n" +
                "Content-Type: application/json\r\n" +
                "Content-Length: " + Encoding.UTF8.GetByteCount(json) + "\r\n\r\n" +
                json);
            Assert.Equal(200, status);
        }

        await PostProbeAsync(new { designators = new[] { "U1", "C1", "C2" }, target_kind = "pcb" });
        await PostProbeAsync(new { designator = "U14", pin = "12" });
        await PostProbeAsync(new { project_path = "MainBoard.PrjPcb" });
        await PostProbeAsync(new { report_url = ".agent_monkey/reports/review.html" });
        await PostProbeAsync(new { library_path = "Parts.PcbLib", library_item = "QFN-48", library_is_symbol = false });

        Assert.Equal(5, received.Count);
        Assert.Equal(new[] { "U1", "C1", "C2" }, received[0].Designators);
        Assert.Equal("pcb", received[0].TargetKind);
        Assert.Equal("U14", received[1].Designator);
        Assert.Equal("12", received[1].Pin);
        Assert.Equal("MainBoard.PrjPcb", received[2].ProjectPath);
        Assert.Equal(".agent_monkey/reports/review.html", received[3].ReportUrl);
        Assert.Equal("Parts.PcbLib", received[4].LibraryPath);
        Assert.Equal("QFN-48", received[4].LibraryItem);
        Assert.False(received[4].LibraryIsSymbol);
    }

    [Fact]
    public void Orientation_prompt_includes_llms_txt_and_agent_tips_urls()
    {
        var snap = new TerminalContextSnapshot(
            "26.12.2",
            @"C:\work\Board.PrjPcb",
            @"C:\work\Power.SchDoc",
            "SCH",
            0,
            "dark",
            new[] { new DetectedMcpEndpoint("agent-monkey", "http://127.0.0.1:8770/mcp") });

        string prompt = TerminalCliCatalog.BuildOrientationPrompt(snap);

        Assert.Contains("http://127.0.0.1:8770/llms.txt", prompt);
        Assert.Contains("/docs/guides/agent-tips.html", prompt);
        Assert.Contains("altium://refs/", prompt);
        Assert.Contains("altium-monkey", prompt);
        Assert.Contains(".pas", prompt);
        Assert.Contains("fab view", prompt, StringComparison.OrdinalIgnoreCase);
        Assert.Contains(".agent_monkey/reports/", prompt);
        Assert.Contains("save_to_project: true", prompt);
        Assert.Contains("Top/Bottom", prompt);
        Assert.True(TerminalCliCatalog.DefaultSystemPrompt.Length <= 3200,
            "DefaultSystemPrompt grew too long for Windows .cmd shims: " + TerminalCliCatalog.DefaultSystemPrompt.Length);
    }

    [Fact]
    public void Built_in_quick_prompts_enforce_monkey_kit_reports_prior_history_and_safety()
    {
        var seenIds = new HashSet<string>(StringComparer.Ordinal);
        Assert.True(TerminalPromptStore.BuiltInQuickPrompts.Count >= 12);

        foreach (QuickPromptItem item in TerminalPromptStore.BuiltInQuickPrompts)
        {
            Assert.True(seenIds.Add(item.Id), "Duplicate built-in prompt id: " + item.Id);
            Assert.True(item.IsBuiltIn);
            Assert.False(string.IsNullOrWhiteSpace(item.Title));
            Assert.False(string.IsNullOrWhiteSpace(item.Category));
            Assert.DoesNotContain("\r", item.Prompt);
            Assert.DoesNotContain("\n", item.Prompt);
            Assert.True(item.Prompt.Length <= 1100, item.Id + " prompt length too long: " + item.Prompt.Length);
            Assert.Contains("do not modify or save design files", item.Prompt, StringComparison.OrdinalIgnoreCase);
            Assert.Contains("Monkey Kit", item.Prompt, StringComparison.OrdinalIgnoreCase);
            Assert.Contains(".agent_monkey/reports/", item.Prompt);
            Assert.Contains("save_to_project: true", item.Prompt);
            Assert.Contains("YYYYMMDD-HHMM.html", item.Prompt);
            Assert.Contains("altium://", item.Prompt);
        }
    }

    [Fact]
    public async Task Quick_prompts_endpoint_adds_lists_and_deletes_custom_prompts()
    {
        string tempSettings = Path.Combine(Path.GetTempPath(), "am-qp-" + Guid.NewGuid().ToString("N"), "terminal-settings.json");
        try
        {
            using var host = new TestServer(terminalSettingsPath: tempSettings);
            string token = host.Server.Terminal.PageToken;
            string nonce = host.Server.Terminal.ControlNonce;

            // Built-ins appear in /status by default
            (int stStatus, string stBody) = await host.SendAsync(
                "GET /terminal/" + token + "/status HTTP/1.1\r\n" +
                "Host: 127.0.0.1:" + host.Port + "\r\n" +
                "X-Terminal-Nonce: " + nonce + "\r\n\r\n");
            Assert.Equal(200, stStatus);
            using (JsonDocument statusDoc = JsonDocument.Parse(stBody))
            {
                List<string?> titles = new();
                foreach (JsonElement qp in statusDoc.RootElement.GetProperty("quick_prompts").EnumerateArray())
                {
                    titles.Add(qp.GetProperty("title").GetString());
                }

                Assert.Contains("Power Tree Map", titles);
                Assert.Contains("Bus Cap & Pull-Ups", titles);
                Assert.Contains("Impedance & Stackup Audit", titles);
            }

            // Add a custom quick prompt
            string addJson = JsonSerializer.Serialize(new
            {
                action = "add",
                title = "Thermal Audit",
                prompt = "Inspect regulators and compute worst-case power dissipation."
            });
            (int addStatus, string addBody) = await host.SendAsync(
                "POST /terminal/" + token + "/quick-prompts HTTP/1.1\r\n" +
                "Host: 127.0.0.1:" + host.Port + "\r\n" +
                "Origin: http://127.0.0.1:" + host.Port + "\r\n" +
                "X-Terminal-Nonce: " + nonce + "\r\n" +
                "Content-Type: application/json\r\n" +
                "Content-Length: " + Encoding.UTF8.GetByteCount(addJson) + "\r\n\r\n" +
                addJson);
            Assert.Equal(200, addStatus);
            Assert.Contains("Thermal Audit", addBody);

            using JsonDocument addedDoc = JsonDocument.Parse(addBody);
            string addedId = addedDoc.RootElement.GetProperty("added_id").GetString()!;
            Assert.StartsWith("user-", addedId);

            // Delete the custom quick prompt
            string delJson = JsonSerializer.Serialize(new { action = "delete", id = addedId });
            (int delStatus, string delBody) = await host.SendAsync(
                "POST /terminal/" + token + "/quick-prompts HTTP/1.1\r\n" +
                "Host: 127.0.0.1:" + host.Port + "\r\n" +
                "Origin: http://127.0.0.1:" + host.Port + "\r\n" +
                "X-Terminal-Nonce: " + nonce + "\r\n" +
                "Content-Type: application/json\r\n" +
                "Content-Length: " + Encoding.UTF8.GetByteCount(delJson) + "\r\n\r\n" +
                delJson);
            Assert.Equal(200, delStatus);
            Assert.DoesNotContain("Thermal Audit", delBody);
        }
        finally
        {
            string? dir = Path.GetDirectoryName(tempSettings);
            if (!string.IsNullOrWhiteSpace(dir) && Directory.Exists(dir))
            {
                Directory.Delete(dir, recursive: true);
            }
        }
    }

    [Fact]
    public void BuildChildPath_prepends_x3_and_extra_tool_directories_without_duplicates()
    {
        var dirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            @"C:\Tools\x3",
            @"C:\CustomBin",
            @"C:\ExtRoot",
            @"C:\ExtRoot\companion",
            @"C:\Work\dev\.local\bin",
        };
        var files = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            @"C:\Tools\x3\x3.exe",
            @"C:\ExtRoot\companion\x3.exe",
        };

        string? result = TerminalSessionManager.BuildChildPath(
            currentPath: @"C:\Windows\System32;C:\CustomBin",
            x3ExeEnv: @"C:\Tools\x3\x3.exe",
            extraPathEnv: @"C:\CustomBin",
            assemblyDirectory: @"C:\ExtRoot\ad-agent-monkey",
            configuredExtraDirs: null,
            directoryExists: d => dirs.Contains(d),
            fileExists: f => files.Contains(f),
            getSubdirectories: d => string.Equals(d, @"C:\ExtRoot", StringComparison.OrdinalIgnoreCase)
                ? new[] { @"C:\ExtRoot\ad-agent-monkey", @"C:\ExtRoot\companion" }
                : Array.Empty<string>(),
            localAppData: @"C:\Work\dev\AppData\Local",
            userProfile: @"C:\Work\dev");

        Assert.NotNull(result);
        string[] parts = result!.Split(';');
        Assert.Equal(@"C:\Tools\x3", parts[0]);
        Assert.Contains(@"C:\ExtRoot\companion", parts);
        Assert.Contains(@"C:\Work\dev\.local\bin", parts);
        Assert.Single(parts, p => string.Equals(p, @"C:\CustomBin", StringComparison.OrdinalIgnoreCase));
    }

    [Fact]
    public async Task WebSocket_takeover_supersedes_client_without_clearing_new_attachment()
    {
        if (!OperatingSystem.IsWindows())
        {
            return;
        }

        using var host = new TestServer();
        (string sessionId, string nonce) = host.Server.Terminal.CreateDirectSessionForTest("cmd.exe", Path.GetTempPath());
        string wsPath = "/terminal/" + sessionId + "/ws";
        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(15));

        using var client1 = new ClientWebSocket();
        client1.Options.SetRequestHeader("Origin", "http://127.0.0.1:" + host.Port);
        client1.Options.AddSubProtocol("am-pty");
        client1.Options.AddSubProtocol("nonce." + nonce);
        await client1.ConnectAsync(new Uri("ws://127.0.0.1:" + host.Port + wsPath), cts.Token);

        // Default second attach must still reject with 409 session_already_attached
        string key = Convert.ToBase64String(Encoding.ASCII.GetBytes("0123456789abcdef"));
        (int conflictStatus, string conflictBody) = await host.SendAsync(
            "GET " + wsPath + " HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "Origin: http://127.0.0.1:" + host.Port + "\r\n" +
            "Upgrade: websocket\r\n" +
            "Connection: Upgrade\r\n" +
            "Sec-WebSocket-Key: " + key + "\r\n" +
            "Sec-WebSocket-Version: 13\r\n" +
            "Sec-WebSocket-Protocol: am-pty, nonce." + nonce + "\r\n\r\n");
        Assert.Equal(409, conflictStatus);
        Assert.Equal("session_already_attached", TestServer.Code(conflictBody));

        // Explicit ?takeover=1 supersedes client1 cleanly
        using var client2 = new ClientWebSocket();
        client2.Options.SetRequestHeader("Origin", "http://127.0.0.1:" + host.Port);
        client2.Options.AddSubProtocol("am-pty");
        client2.Options.AddSubProtocol("nonce." + nonce);
        await client2.ConnectAsync(new Uri("ws://127.0.0.1:" + host.Port + wsPath + "?takeover=1"), cts.Token);

        // Wait briefly for client1 teardown to unwind, then confirm client2 still owns the slot
        await Task.Delay(250, cts.Token);
        (int thirdStatus, string thirdBody) = await host.SendAsync(
            "GET " + wsPath + " HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "Origin: http://127.0.0.1:" + host.Port + "\r\n" +
            "Upgrade: websocket\r\n" +
            "Connection: Upgrade\r\n" +
            "Sec-WebSocket-Key: " + key + "\r\n" +
            "Sec-WebSocket-Version: 13\r\n" +
            "Sec-WebSocket-Protocol: am-pty, nonce." + nonce + "\r\n\r\n");
        Assert.Equal(409, thirdStatus);
        Assert.Equal("session_already_attached", TestServer.Code(thirdBody));

        // Verify client2 receives live output
        byte[] cmdMsg = Encoding.UTF8.GetBytes(JsonSerializer.Serialize(new { type = "input", data = "echo TAKEOVER_OK_42\r\n" }));
        await client2.SendAsync(new ArraySegment<byte>(cmdMsg), WebSocketMessageType.Text, endOfMessage: true, cts.Token);
        string received = await ReadUntilContainsAsync(client2, "TAKEOVER_OK_42", cts.Token);
        Assert.Contains("TAKEOVER_OK_42", received);
    }

    [Fact]
    public async Task WebSocket_since_offset_replays_only_missing_delta_without_duplication()
    {
        if (!OperatingSystem.IsWindows())
        {
            return;
        }

        using var host = new TestServer();
        (string sessionId, string nonce) = host.Server.Terminal.CreateDirectSessionForTest("cmd.exe", Path.GetTempPath());
        string wsPath = "/terminal/" + sessionId + "/ws";
        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(15));

        long clientOffset = 0;
        using (var client1 = new ClientWebSocket())
        {
            client1.Options.SetRequestHeader("Origin", "http://127.0.0.1:" + host.Port);
            client1.Options.AddSubProtocol("am-pty");
            client1.Options.AddSubProtocol("nonce." + nonce);
            await client1.ConnectAsync(new Uri("ws://127.0.0.1:" + host.Port + wsPath), cts.Token);

            // Use cmd.exe single-caret escape (^9) so ConPTY input echo contains '^' and only command stdout matches DELTA_FIRST_9911.
            byte[] cmd1 = Encoding.UTF8.GetBytes(JsonSerializer.Serialize(new { type = "input", data = "echo DELTA_FIRST_^9911\r\n" }));
            await client1.SendAsync(new ArraySegment<byte>(cmd1), WebSocketMessageType.Text, endOfMessage: true, cts.Token);

            (string text1, long endOffset1, _) = await ReadUntilContainsWithOffsetAsync(client1, "DELTA_FIRST_9911", cts.Token);
            Assert.Contains("DELTA_FIRST_9911", text1);
            clientOffset = endOffset1;
            await client1.CloseAsync(WebSocketCloseStatus.NormalClosure, "bye", cts.Token);
        }

        await Task.Delay(150, cts.Token);

        using var client2 = new ClientWebSocket();
        client2.Options.SetRequestHeader("Origin", "http://127.0.0.1:" + host.Port);
        client2.Options.AddSubProtocol("am-pty");
        client2.Options.AddSubProtocol("nonce." + nonce);
        await client2.ConnectAsync(new Uri("ws://127.0.0.1:" + host.Port + wsPath + "?since=" + clientOffset), cts.Token);

        byte[] cmd2 = Encoding.UTF8.GetBytes(JsonSerializer.Serialize(new { type = "input", data = "echo DELTA_SECOND_^8822\r\n" }));
        await client2.SendAsync(new ArraySegment<byte>(cmd2), WebSocketMessageType.Text, endOfMessage: true, cts.Token);

        (string text2, _, bool? syncReset) = await ReadUntilContainsWithOffsetAsync(client2, "DELTA_SECOND_8822", cts.Token);
        Assert.False(syncReset ?? true);
        Assert.Contains("DELTA_SECOND_8822", text2);
        Assert.DoesNotContain("DELTA_FIRST_9911", text2);
    }

    [Fact]
    public async Task Status_omits_session_nonces_and_popout_detaches_active_client_first()
    {
        if (!OperatingSystem.IsWindows())
        {
            return;
        }

        bool? attachedDuringPopoutCallback = null;
        TestServer? hostRef = null;
        string? createdSessionId = null;

        using var host = new TestServer(terminalPopOut: sid =>
        {
            if (hostRef is not null && !string.IsNullOrWhiteSpace(sid))
            {
                string tok = hostRef.Server.Terminal.PageToken;
                string cn = hostRef.Server.Terminal.ControlNonce;
                (_, string infoBody) = hostRef.SendAsync(
                    "GET /terminal/" + tok + "/sessions/" + sid + " HTTP/1.1\r\n" +
                    "Host: 127.0.0.1:" + hostRef.Port + "\r\n" +
                    "X-Terminal-Nonce: " + cn + "\r\n\r\n").GetAwaiter().GetResult();
                using JsonDocument doc = JsonDocument.Parse(infoBody);
                attachedDuringPopoutCallback = doc.RootElement.GetProperty("attached").GetBoolean();
            }
        });
        hostRef = host;

        (string sessionId, string nonce) = host.Server.Terminal.CreateDirectSessionForTest("cmd.exe", Path.GetTempPath());
        createdSessionId = sessionId;
        string token = host.Server.Terminal.PageToken;
        string controlNonce = host.Server.Terminal.ControlNonce;
        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(10));

        using var client = new ClientWebSocket();
        client.Options.SetRequestHeader("Origin", "http://127.0.0.1:" + host.Port);
        client.Options.AddSubProtocol("am-pty");
        client.Options.AddSubProtocol("nonce." + nonce);
        await client.ConnectAsync(new Uri("ws://127.0.0.1:" + host.Port + "/terminal/" + sessionId + "/ws"), cts.Token);

        // GET /status must expose non-secret session metadata (NEVER the session nonce)
        (int stStatus, string stBody) = await host.SendAsync(
            "GET /terminal/" + token + "/status HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "X-Terminal-Nonce: " + controlNonce + "\r\n\r\n");
        Assert.Equal(200, stStatus);
        Assert.DoesNotContain(nonce, stBody, StringComparison.Ordinal);
        using (JsonDocument statusDoc = JsonDocument.Parse(stBody))
        {
            JsonElement sessionsEl = statusDoc.RootElement.GetProperty("sessions");
            Assert.Equal(1, sessionsEl.GetArrayLength());
            JsonElement s0 = sessionsEl[0];
            Assert.Equal(createdSessionId, s0.GetProperty("session_id").GetString());
            Assert.True(s0.GetProperty("attached").GetBoolean());
            Assert.False(s0.TryGetProperty("nonce", out _));
        }

        // POST /popout detaches the active client before firing TerminalPopOut
        string popJson = JsonSerializer.Serialize(new { session_id = sessionId });
        (int popStatus, _) = await host.SendAsync(
            "POST /terminal/" + token + "/popout HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "Origin: http://127.0.0.1:" + host.Port + "\r\n" +
            "X-Terminal-Nonce: " + controlNonce + "\r\n" +
            "Content-Type: application/json\r\n" +
            "Content-Length: " + Encoding.UTF8.GetByteCount(popJson) + "\r\n\r\n" +
            popJson);
        Assert.Equal(200, popStatus);
        Assert.Equal(false, attachedDuringPopoutCallback);
    }

    [Fact]
    public async Task Slow_context_provider_does_not_stall_index_or_status()
    {
        using var host = new TestServer(
            terminalContext: async _ =>
            {
                // Deliberately ignore CancellationToken to verify hard timeout bounding.
                await Task.Delay(TimeSpan.FromSeconds(30));
                return new TerminalContextSnapshot("26.12", null, null, null, 0, "dark", Array.Empty<DetectedMcpEndpoint>());
            },
            terminalTheme: () => "light");

        string token = host.Server.Terminal.PageToken;
        string controlNonce = host.Server.Terminal.ControlNonce;

        var indexSw = System.Diagnostics.Stopwatch.StartNew();
        (int htmlStatus, string htmlBody) = await host.SendAsync(
            "GET /terminal/" + token + "/index.html HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n\r\n");
        indexSw.Stop();
        Assert.Equal(200, htmlStatus);
        Assert.Contains("data-theme=\"light\"", htmlBody);
        Assert.True(indexSw.Elapsed < TimeSpan.FromSeconds(3), "GET index.html took too long: " + indexSw.Elapsed);

        var statusSw = System.Diagnostics.Stopwatch.StartNew();
        (int stStatus, string stBody) = await host.SendAsync(
            "GET /terminal/" + token + "/status HTTP/1.1\r\n" +
            "Host: 127.0.0.1:" + host.Port + "\r\n" +
            "X-Terminal-Nonce: " + controlNonce + "\r\n\r\n");
        statusSw.Stop();
        Assert.Equal(200, stStatus);
        Assert.Contains("\"theme\":\"light\"", stBody);
        Assert.True(statusSw.Elapsed < TimeSpan.FromSeconds(5), "GET status took too long: " + statusSw.Elapsed);
    }

    [Fact]
    public async Task WebSocket_ping_replies_pong_and_oversized_input_does_not_disconnect()
    {
        if (!OperatingSystem.IsWindows())
        {
            return;
        }

        using var host = new TestServer();
        (string sessionId, string nonce) = host.Server.Terminal.CreateDirectSessionForTest("cmd.exe", Path.GetTempPath());
        string wsPath = "/terminal/" + sessionId + "/ws";
        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(15));

        using var client = new ClientWebSocket();
        client.Options.SetRequestHeader("Origin", "http://127.0.0.1:" + host.Port);
        client.Options.AddSubProtocol("am-pty");
        client.Options.AddSubProtocol("nonce." + nonce);
        await client.ConnectAsync(new Uri("ws://127.0.0.1:" + host.Port + wsPath), cts.Token);

        // 1. Ping -> Pong
        byte[] pingBytes = Encoding.UTF8.GetBytes("{\"type\":\"ping\"}");
        await client.SendAsync(new ArraySegment<byte>(pingBytes), WebSocketMessageType.Text, endOfMessage: true, cts.Token);
        string pongText = await ReadTextFrameContainingAsync(client, "\"type\":\"pong\"", cts.Token);
        Assert.Contains("\"type\":\"pong\"", pongText);

        // 2. Oversized client message (>512 KB) returns error JSON without closing socket
        string huge = new string('A', 600 * 1024);
        byte[] hugeMsg = Encoding.UTF8.GetBytes("{\"type\":\"input\",\"data\":\"" + huge + "\"}");
        await client.SendAsync(new ArraySegment<byte>(hugeMsg), WebSocketMessageType.Text, endOfMessage: true, cts.Token);
        string errText = await ReadTextFrameContainingAsync(client, "\"code\":\"message_too_large\"", cts.Token);
        Assert.Contains("\"type\":\"error\"", errText);
        Assert.Equal(WebSocketState.Open, client.State);

        // 3. Session is still alive and accepts normal input
        byte[] okCmd = Encoding.UTF8.GetBytes(JsonSerializer.Serialize(new { type = "input", data = "echo ALIVE_AFTER_HUGE_77\r\n" }));
        await client.SendAsync(new ArraySegment<byte>(okCmd), WebSocketMessageType.Text, endOfMessage: true, cts.Token);
        string outText = await ReadUntilContainsAsync(client, "ALIVE_AFTER_HUGE_77", cts.Token);
        Assert.Contains("ALIVE_AFTER_HUGE_77", outText);
    }

    [Fact]
    public async Task Stalled_websocket_client_does_not_block_pty_pump_or_stop_session()
    {
        if (!OperatingSystem.IsWindows())
        {
            return;
        }

        using var host = new TestServer();
        (string sessionId, string nonce) = host.Server.Terminal.CreateDirectSessionForTest(
            "cmd.exe /c \"for /L %i in (1,1,4000) do @echo STREAM_LINE_%i_0123456789abcdefghijklmnopqrstuvwxyz0123456789abcdefghijklmnopqrstuvwxyz\"",
            Path.GetTempPath());
        string wsPath = "/terminal/" + sessionId + "/ws";
        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(10));

        // Connect a WebSocket client and intentionally NEVER call ReceiveAsync so the
        // TCP window and bounded outbound channel fill up under heavy ConPTY output.
        using var stalledClient = new ClientWebSocket();
        stalledClient.Options.SetRequestHeader("Origin", "http://127.0.0.1:" + host.Port);
        stalledClient.Options.AddSubProtocol("am-pty");
        stalledClient.Options.AddSubProtocol("nonce." + nonce);
        await stalledClient.ConnectAsync(new Uri("ws://127.0.0.1:" + host.Port + wsPath), cts.Token);

        await Task.Delay(750, cts.Token);

        var sw = System.Diagnostics.Stopwatch.StartNew();
        host.Server.Terminal.StopSession(sessionId);
        sw.Stop();

        Assert.Equal(0, host.Server.Terminal.ActiveSessionCount);
        Assert.True(sw.Elapsed < TimeSpan.FromSeconds(3), "StopSession stalled: " + sw.Elapsed);
    }

    [Fact]
    public async Task WebSocket_history_rollover_signals_sync_reset_and_handles_malformed_query_and_resize()
    {
        if (!OperatingSystem.IsWindows())
        {
            return;
        }

        using var host = new TestServer();
        // Produce > 80 KB of output so the 64 KB history window rolls over.
        (string sessionId, string nonce) = host.Server.Terminal.CreateDirectSessionForTest(
            "cmd.exe /k \"for /L %i in (1,1,1200) do @echo ROLLOVER_LINE_%i_0123456789abcdefghijklmnopqrstuvwxyz0123456789abcdefghijklmnopqrstuvwxyz\"",
            Path.GetTempPath());
        string token = host.Server.Terminal.PageToken;
        string controlNonce = host.Server.Terminal.ControlNonce;
        string wsPath = "/terminal/" + sessionId + "/ws";
        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(20));

        // Wait until total output exceeds 64 KB
        long outputBytes = 0;
        for (int attempt = 0; attempt < 80; attempt++)
        {
            (_, string infoBody) = await host.SendAsync(
                "GET /terminal/" + token + "/sessions/" + sessionId + " HTTP/1.1\r\n" +
                "Host: 127.0.0.1:" + host.Port + "\r\n" +
                "X-Terminal-Nonce: " + controlNonce + "\r\n\r\n");
            using JsonDocument doc = JsonDocument.Parse(infoBody);
            outputBytes = doc.RootElement.GetProperty("output_bytes").GetInt64();
            if (outputBytes > 70 * 1024)
            {
                break;
            }

            await Task.Delay(100, cts.Token);
        }

        Assert.True(outputBytes > 64 * 1024, "Expected >64KB output, got " + outputBytes);

        // Connect with stale ?since=0 -> server must send sync with reset=true and valid attachment_id
        using (var client = new ClientWebSocket())
        {
            client.Options.SetRequestHeader("Origin", "http://127.0.0.1:" + host.Port);
            client.Options.AddSubProtocol("am-pty");
            client.Options.AddSubProtocol("nonce." + nonce);
            await client.ConnectAsync(new Uri("ws://127.0.0.1:" + host.Port + wsPath + "?since=0"), cts.Token);

            string syncFrame = await ReadTextFrameContainingAsync(client, "\"type\":\"sync\"", cts.Token);
            using JsonDocument syncDoc = JsonDocument.Parse(syncFrame);
            Assert.True(syncDoc.RootElement.GetProperty("reset").GetBoolean());
            long syncAttachmentId = syncDoc.RootElement.GetProperty("attachment_id").GetInt64();
            Assert.True(syncAttachmentId > 0);

            // GET /sessions/<id> must report the same attachment_id
            (_, string infoBody) = await host.SendAsync(
                "GET /terminal/" + token + "/sessions/" + sessionId + " HTTP/1.1\r\n" +
                "Host: 127.0.0.1:" + host.Port + "\r\n" +
                "X-Terminal-Nonce: " + controlNonce + "\r\n\r\n");
            using JsonDocument infoDoc = JsonDocument.Parse(infoBody);
            Assert.Equal(syncAttachmentId, infoDoc.RootElement.GetProperty("attachment_id").GetInt64());

            // Malformed non-numeric resize must be ignored without disconnecting
            byte[] badResize = Encoding.UTF8.GetBytes("{\"type\":\"resize\",\"cols\":\"wide\",\"rows\":null}");
            await client.SendAsync(new ArraySegment<byte>(badResize), WebSocketMessageType.Text, endOfMessage: true, cts.Token);
            byte[] pingBytes = Encoding.UTF8.GetBytes("{\"type\":\"ping\"}");
            await client.SendAsync(new ArraySegment<byte>(pingBytes), WebSocketMessageType.Text, endOfMessage: true, cts.Token);
            string pongFrame = await ReadTextFrameContainingAsync(client, "\"type\":\"pong\"", cts.Token);
            Assert.Contains("\"type\":\"pong\"", pongFrame);

            await client.CloseAsync(WebSocketCloseStatus.NormalClosure, "done", cts.Token);
        }

        // Malformed percent-encoding in query string (?since=%ZZ) must not crash or throw
        await Task.Delay(100, cts.Token);
        using (var client2 = new ClientWebSocket())
        {
            client2.Options.SetRequestHeader("Origin", "http://127.0.0.1:" + host.Port);
            client2.Options.AddSubProtocol("am-pty");
            client2.Options.AddSubProtocol("nonce." + nonce);
            await client2.ConnectAsync(new Uri("ws://127.0.0.1:" + host.Port + wsPath + "?since=%ZZ"), cts.Token);
            Assert.Equal(WebSocketState.Open, client2.State);
            await client2.CloseOutputAsync(WebSocketCloseStatus.NormalClosure, "done", cts.Token);
        }
    }

    private static async Task<string> ReadUntilContainsAsync(ClientWebSocket client, string marker, CancellationToken ct)
    {
        (string text, _, _) = await ReadUntilContainsWithOffsetAsync(client, marker, ct);
        return text;
    }

    private static async Task<(string Text, long Offset, bool? SyncReset)> ReadUntilContainsWithOffsetAsync(
        ClientWebSocket client,
        string marker,
        CancellationToken ct)
    {
        var sb = new StringBuilder();
        byte[] buf = new byte[4096];
        long offset = 0;
        bool? syncReset = null;

        while (!ct.IsCancellationRequested)
        {
            using var ms = new MemoryStream();
            WebSocketReceiveResult r;
            do
            {
                r = await client.ReceiveAsync(new ArraySegment<byte>(buf), ct);
                if (r.MessageType == WebSocketMessageType.Close)
                {
                    return (sb.ToString(), offset, syncReset);
                }

                ms.Write(buf, 0, r.Count);
            }
            while (!r.EndOfMessage);

            byte[] frame = ms.ToArray();
            if (r.MessageType == WebSocketMessageType.Binary)
            {
                offset += frame.Length;
                sb.Append(Encoding.UTF8.GetString(frame));
                if (sb.ToString().Contains(marker, StringComparison.Ordinal))
                {
                    return (sb.ToString(), offset, syncReset);
                }
            }
            else if (r.MessageType == WebSocketMessageType.Text)
            {
                string txt = Encoding.UTF8.GetString(frame);
                try
                {
                    using JsonDocument doc = JsonDocument.Parse(txt);
                    if (doc.RootElement.TryGetProperty("type", out JsonElement t) &&
                        string.Equals(t.GetString(), "sync", StringComparison.Ordinal))
                    {
                        if (doc.RootElement.TryGetProperty("offset", out JsonElement off))
                        {
                            offset = off.GetInt64();
                        }

                        if (doc.RootElement.TryGetProperty("reset", out JsonElement rst))
                        {
                            syncReset = rst.GetBoolean();
                        }
                    }
                }
                catch
                {
                }
            }
        }

        return (sb.ToString(), offset, syncReset);
    }

    private static async Task<string> ReadTextFrameContainingAsync(ClientWebSocket client, string marker, CancellationToken ct)
    {
        byte[] buf = new byte[4096];
        while (!ct.IsCancellationRequested)
        {
            using var ms = new MemoryStream();
            WebSocketReceiveResult r;
            do
            {
                r = await client.ReceiveAsync(new ArraySegment<byte>(buf), ct);
                if (r.MessageType == WebSocketMessageType.Close)
                {
                    return string.Empty;
                }

                ms.Write(buf, 0, r.Count);
            }
            while (!r.EndOfMessage);

            if (r.MessageType == WebSocketMessageType.Text)
            {
                string txt = Encoding.UTF8.GetString(ms.ToArray());
                if (txt.Contains(marker, StringComparison.Ordinal))
                {
                    return txt;
                }
            }
        }

        return string.Empty;
    }

    [Fact]
    public void DiscoverInstalledClis_respects_extra_path_dirs()
    {
        var files = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            @"C:\CustomCliBin\agy.exe",
            @"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        };

        IReadOnlyList<TerminalCliInfo> withoutExtra = TerminalCliCatalog.DiscoverInstalledClis(
            fileExists: f => files.Contains(f),
            pathEnv: @"C:\Windows\System32",
            localAppData: @"C:\EmptyLocal",
            userProfile: @"C:\EmptyUser",
            appData: @"C:\EmptyApp",
            programFiles: @"C:\EmptyPF",
            systemRoot: @"C:\Windows");
        Assert.False(withoutExtra[0].Installed);

        IReadOnlyList<TerminalCliInfo> withExtra = TerminalCliCatalog.DiscoverInstalledClis(
            fileExists: f => files.Contains(f),
            pathEnv: @"C:\Windows\System32",
            localAppData: @"C:\EmptyLocal",
            userProfile: @"C:\EmptyUser",
            appData: @"C:\EmptyApp",
            programFiles: @"C:\EmptyPF",
            systemRoot: @"C:\Windows",
            extraPathDirs: new[] { @"C:\CustomCliBin" });
        Assert.True(withExtra[0].Installed);
        Assert.Equal(@"C:\CustomCliBin\agy.exe", withExtra[0].ExecutablePath);
    }

    [Fact]
    public void DynamicViewsRegistry_HasView_tracks_active_and_missing_tokens()
    {
        var registry = new DynamicViewsRegistry();
        string rel = registry.RegisterInlineHtml("<html><body>ok</body></html>", "Test");
        string? token = DynamicViewsRegistry.ExtractToken(rel);
        Assert.NotNull(token);
        Assert.True(registry.HasView(token));
        Assert.False(registry.HasView("nonexistent-token"));
        Assert.False(registry.HasView(null));
    }

    [Fact]
    public void BuildChildEnvironment_injects_agent_monkey_port_and_url()
    {
        Dictionary<string, string> env = TerminalSessionManager.BuildChildEnvironment(
            port: 8773,
            currentPath: @"C:\Windows\System32",
            x3ExeEnv: null,
            extraPathEnv: null,
            assemblyDirectory: null,
            configuredExtraDirs: null);

        Assert.Equal("8773", env["AGENT_MONKEY_PORT"]);
        Assert.Equal("http://127.0.0.1:8773", env["AGENT_MONKEY_URL"]);
    }

    [Fact]
    public async Task Terminal_session_child_process_receives_agent_monkey_port_environment()
    {
        if (!OperatingSystem.IsWindows())
        {
            return;
        }

        using var host = new TestServer();
        (string sessionId, string nonce) = host.Server.Terminal.CreateDirectSessionForTest("cmd.exe", Path.GetTempPath());
        string wsPath = "/terminal/" + sessionId + "/ws";
        using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(15));

        using var client = new ClientWebSocket();
        client.Options.SetRequestHeader("Origin", "http://127.0.0.1:" + host.Port);
        client.Options.AddSubProtocol("am-pty");
        client.Options.AddSubProtocol("nonce." + nonce);
        await client.ConnectAsync(new Uri("ws://127.0.0.1:" + host.Port + wsPath), cts.Token);

        string expectedMarker = "AM_PORT=" + host.Port.ToString(System.Globalization.CultureInfo.InvariantCulture);
        byte[] cmd = Encoding.UTF8.GetBytes(JsonSerializer.Serialize(new { type = "input", data = "echo AM_PORT=%AGENT_MONKEY_PORT%\r\n" }));
        await client.SendAsync(new ArraySegment<byte>(cmd), WebSocketMessageType.Text, endOfMessage: true, cts.Token);

        string output = await ReadUntilContainsAsync(client, expectedMarker, cts.Token);
        Assert.Contains(expectedMarker, output);
    }

    [Fact]
    public async Task ConPtyProcess_dispose_terminates_actively_outputting_child_quickly()
    {
        if (!OperatingSystem.IsWindows())
        {
            return;
        }

        using var readCts = new CancellationTokenSource();
        var gotOutput = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        ConPtyProcess pty = ConPtyProcess.Start(
            "cmd.exe /c \"for /L %i in (1,1,100000) do @echo STREAM_LINE_%i\"",
            Path.GetTempPath(),
            cols: 80,
            rows: 24);

        Task readTask = pty.ReadOutputLoopAsync(
            (buf, len) =>
            {
                if (len > 0)
                {
                    gotOutput.TrySetResult(true);
                }

                return Task.CompletedTask;
            },
            readCts.Token);

        try
        {
            Task first = await Task.WhenAny(gotOutput.Task, Task.Delay(TimeSpan.FromSeconds(5)));
            Assert.Same(gotOutput.Task, first);

            // Cancel the consumer token first (mirroring TerminalSession.Dispose), then dispose PTY.
            readCts.Cancel();
            var sw = System.Diagnostics.Stopwatch.StartNew();
            pty.Dispose();
            sw.Stop();

            Assert.True(sw.Elapsed < TimeSpan.FromSeconds(3), $"ConPtyProcess.Dispose took {sw.Elapsed.TotalMilliseconds:F0} ms");
            Task drained = await Task.WhenAny(readTask, Task.Delay(TimeSpan.FromSeconds(3)));
            Assert.Same(readTask, drained);
        }
        finally
        {
            readCts.Cancel();
            pty.Dispose();
        }
    }
}
