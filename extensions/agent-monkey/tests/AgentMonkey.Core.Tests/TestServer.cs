using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using AgentMonkey.Core.Generated;
using AgentMonkey.Core.Operations;
using AgentMonkey.Core.Terminal;

namespace AgentMonkey.Core.Tests;

/// <summary>Runs work on a background task, optionally holding it until released.</summary>
internal sealed class FakeUiInvoker : IUiInvoker
{
    private readonly ManualResetEventSlim gate = new ManualResetEventSlim(true);

    public int Started;

    public void Hold() => gate.Reset();

    public void Release() => gate.Set();

    public Task<T> InvokeAsync<T>(Func<T> work) => Task.Run(() =>
    {
        Interlocked.Increment(ref Started);
        gate.Wait(TimeSpan.FromSeconds(10));
        return work();
    });
}

/// <summary>An Agent Monkey server on an ephemeral port with fake host operations.</summary>
internal sealed class TestServer : IDisposable
{
    public const string Token = "0123456789abcdef0123456789abcdef";

    public TestServer(
        TimeSpan? queueTimeout = null,
        Action<Dictionary<string, HostOperation>>? configure = null,
        TimeSpan? runTimeout = null,
        string? docsDirectory = null,
        string? terminalSettingsPath = null,
        Func<CancellationToken, Task<TerminalContextSnapshot>>? terminalContext = null,
        Func<TerminalProbeRequest, CancellationToken, Task<TerminalProbeResult>>? terminalProbe = null,
        Func<string>? terminalTheme = null,
        Action<string?>? terminalPopOut = null)
    {
        var operations = GeneratedOperations.All
            .Where(operation => operation.Name != AgentMonkeyServer.HealthOperation)
            .ToDictionary(
                operation => operation.Name,
                operation => (HostOperation)((_, _) => throw OperationException.NotFound("document_not_found", operation.Name + " is not faked")));
        operations["get_session"] = (_, writer) => WriteSession(writer, "C:/work/board.PrjPcb");
        configure?.Invoke(operations);
        Queue = new UiWorkQueue(Invoker, () => Busy, queueTimeout, runTimeout);
        Server = new AgentMonkeyServer(new AgentMonkeyServerOptions(
            new ServerIdentity("2026.11.13.0", "26.10.1.6", 4242, new DateTimeOffset(2026, 11, 13, 12, 0, 0, TimeSpan.Zero)),
            operations,
            Queue,
            () => CurrentToken,
            _ => { })
        {
            Port = 0,
            DocsDirectory = docsDirectory,
            TerminalSettingsPath = terminalSettingsPath ?? Path.Combine(Path.GetTempPath(), "agent-monkey-test-terminal-" + Guid.NewGuid().ToString("N") + ".json"),
            TerminalContext = terminalContext,
            TerminalTheme = terminalTheme,
            TerminalPopOut = terminalPopOut,
            TerminalProbe = terminalProbe,
        });
        Server.Start();
    }

    public FakeUiInvoker Invoker { get; } = new FakeUiInvoker();

    public UiWorkQueue Queue { get; }

    public AgentMonkeyServer Server { get; }

    public bool Busy { get; set; }

    public string? CurrentToken { get; set; } = Token;

    public int Port => Server.Port;

    public void Dispose()
    {
        Invoker.Release();
        Server.Dispose();
    }

    public static void WriteSession(Utf8JsonWriter writer, string focusedProject)
    {
        writer.WriteStartObject();
        writer.WriteString("type", "agent_monkey.session");
        writer.WriteString("version", "a0");
        writer.WriteString("source", "live");
        writer.WriteString("extension_version", "2026.11.13.0");
        writer.WriteString("host_version", "26.10.1.6");
        writer.WriteNumber("process_id", 4242);
        writer.WriteString("focused_project_path", focusedProject);
        writer.WriteString("current_document_path", string.Empty);
        writer.WriteString("current_document_kind", string.Empty);
        writer.WriteNumber("open_project_count", 1);
        writer.WriteEndObject();
    }

    public Task<(int Status, string Body)> PostAsync(string operation, string body, string? token = Token)
    {
        string auth = token is null ? string.Empty : "Authorization: Bearer " + token + "\r\n";
        return SendAsync(
            "POST /api/v1/ops/" + operation + " HTTP/1.1\r\nHost: 127.0.0.1:" + Port + "\r\n" + auth +
            "Content-Type: application/json\r\nContent-Length: " + Encoding.UTF8.GetByteCount(body) + "\r\n\r\n" + body);
    }

    public async Task<(int Status, string Body)> SendAsync(string request)
    {
        using var client = new TcpClient();
        await client.ConnectAsync("127.0.0.1", Port);
        NetworkStream stream = client.GetStream();
        byte[] bytes = Encoding.UTF8.GetBytes(request);
        await stream.WriteAsync(bytes);
        var response = new StringBuilder();
        byte[] buffer = new byte[8192];
        int read;
        try
        {
            while ((read = await stream.ReadAsync(buffer)) > 0)
            {
                response.Append(Encoding.UTF8.GetString(buffer, 0, read));
            }
        }
        catch (System.IO.IOException)
        {
            // The server may reset a connection whose request body it refused to read.
        }

        string text = response.ToString();
        int status = int.Parse(text.Substring(9, 3), System.Globalization.CultureInfo.InvariantCulture);
        int split = text.IndexOf("\r\n\r\n", StringComparison.Ordinal);
        return (status, text.Substring(split + 4));
    }

    public static string? Code(string body)
    {
        using JsonDocument document = JsonDocument.Parse(body);
        return document.RootElement.GetProperty("code").GetString();
    }
}
