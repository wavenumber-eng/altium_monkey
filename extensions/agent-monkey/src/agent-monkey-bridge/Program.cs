using System;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace AgentMonkey.Bridge;

internal static class Program
{
    public static async Task<int> Main(string[] args)
    {
        Console.InputEncoding = new UTF8Encoding(encoderShouldEmitUTF8Identifier: false);
        Console.OutputEncoding = new UTF8Encoding(encoderShouldEmitUTF8Identifier: false);

        if (!BridgeOptions.TryParse(args, Environment.GetEnvironmentVariable, out BridgeOptions? options, out string? error) || options is null)
        {
            await Console.Error.WriteLineAsync("agent-monkey-bridge: " + (error ?? "Invalid arguments.")).ConfigureAwait(false);
            WriteUsage();
            return 2;
        }

        if (options.ShowHelp)
        {
            WriteUsage();
            return 0;
        }

        using var cts = new CancellationTokenSource();
        Console.CancelKeyPress += (_, e) =>
        {
            e.Cancel = true;
            cts.Cancel();
        };

        using var httpClient = BridgeSession.CreateDefaultHttpClient();
        var session = new BridgeSession(options, httpClient, Console.In, Console.Out, Console.Error);
        return await session.RunAsync(cts.Token).ConfigureAwait(false);
    }

    private static void WriteUsage()
    {
        Console.Error.WriteLine("Usage: agent-monkey-bridge [--url <http://127.0.0.1:8770/mcp>] [--port <1024-65535>] [--token-file <path>]");
        Console.Error.WriteLine("Bridges newline-delimited MCP JSON-RPC on stdin/stdout to Agent Monkey's local HTTP /mcp endpoint.");
        Console.Error.WriteLine("Environment: AGENT_MONKEY_PORT overrides the default port (8770) when --url and --port are omitted.");
    }
}
