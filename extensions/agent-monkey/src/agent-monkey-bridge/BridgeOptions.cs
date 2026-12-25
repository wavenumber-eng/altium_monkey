using System;
using System.Globalization;
using System.IO;

namespace AgentMonkey.Bridge;

/// <summary>Parsed CLI and environment configuration for <c>agent-monkey-bridge</c>.</summary>
internal sealed class BridgeOptions
{
    public const int DefaultPort = 8770;
    public const int MinimumPort = 1024;
    public const int MaximumPort = 65535;
    public const string PortEnvironmentVariable = "AGENT_MONKEY_PORT";

    public BridgeOptions(Uri endpointUri, string tokenFilePath, bool showHelp = false)
    {
        EndpointUri = endpointUri;
        TokenFilePath = tokenFilePath;
        ShowHelp = showHelp;
    }

    public Uri EndpointUri { get; }

    public string TokenFilePath { get; }

    public bool ShowHelp { get; }

    public int Port => EndpointUri.Port;

    public string HostAndPort => EndpointUri.Host + ":" + EndpointUri.Port.ToString(CultureInfo.InvariantCulture);

    public static string DefaultTokenFilePath() =>
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "AgentMonkey", "token");

    public static int ResolvePort(string? rawPort)
    {
        if (!string.IsNullOrWhiteSpace(rawPort) &&
            int.TryParse(rawPort.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out int parsed) &&
            parsed >= MinimumPort && parsed <= MaximumPort)
        {
            return parsed;
        }

        return DefaultPort;
    }

    public static bool TryParse(
        string[] args,
        Func<string, string?>? getEnvironmentVariable,
        out BridgeOptions? options,
        out string? error)
    {
        getEnvironmentVariable ??= Environment.GetEnvironmentVariable;
        string? explicitUrl = null;
        int? explicitPort = null;
        string? explicitTokenFile = null;

        for (int i = 0; i < args.Length; i++)
        {
            string arg = args[i];
            if (string.Equals(arg, "--help", StringComparison.Ordinal) ||
                string.Equals(arg, "-h", StringComparison.Ordinal))
            {
                int helpPort = ResolvePort(getEnvironmentVariable(PortEnvironmentVariable));
                options = new BridgeOptions(
                    new Uri("http://127.0.0.1:" + helpPort.ToString(CultureInfo.InvariantCulture) + "/mcp"),
                    DefaultTokenFilePath(),
                    showHelp: true);
                error = null;
                return true;
            }

            if (TryReadOptionValue(args, ref i, "--url", out string? urlValue, out error))
            {
                explicitUrl = urlValue;
                continue;
            }

            if (error is not null)
            {
                options = null;
                return false;
            }

            if (TryReadOptionValue(args, ref i, "--port", out string? portValue, out error))
            {
                if (!int.TryParse(portValue, NumberStyles.Integer, CultureInfo.InvariantCulture, out int parsedPort) ||
                    parsedPort < MinimumPort || parsedPort > MaximumPort)
                {
                    options = null;
                    error = "Invalid --port value '" + portValue + "'. Expected an integer between " +
                        MinimumPort.ToString(CultureInfo.InvariantCulture) + " and " +
                        MaximumPort.ToString(CultureInfo.InvariantCulture) + ".";
                    return false;
                }

                explicitPort = parsedPort;
                continue;
            }

            if (error is not null)
            {
                options = null;
                return false;
            }

            if (TryReadOptionValue(args, ref i, "--token-file", out string? tokenValue, out error))
            {
                if (string.IsNullOrWhiteSpace(tokenValue))
                {
                    options = null;
                    error = "--token-file requires a non-empty file path.";
                    return false;
                }

                explicitTokenFile = tokenValue.Trim();
                continue;
            }

            if (error is not null)
            {
                options = null;
                return false;
            }

            options = null;
            error = "Unknown argument: " + arg;
            return false;
        }

        Uri endpointUri;
        if (!string.IsNullOrWhiteSpace(explicitUrl))
        {
            if (!Uri.TryCreate(explicitUrl.Trim(), UriKind.Absolute, out Uri? parsedUri) ||
                (parsedUri.Scheme != Uri.UriSchemeHttp && parsedUri.Scheme != Uri.UriSchemeHttps))
            {
                options = null;
                error = "Invalid --url value '" + explicitUrl + "'. Expected an http:// or https:// URL.";
                return false;
            }

            endpointUri = parsedUri;
        }
        else
        {
            int port = explicitPort ?? ResolvePort(getEnvironmentVariable(PortEnvironmentVariable));
            endpointUri = new Uri("http://127.0.0.1:" + port.ToString(CultureInfo.InvariantCulture) + "/mcp");
        }

        string tokenFile = explicitTokenFile ?? DefaultTokenFilePath();
        options = new BridgeOptions(endpointUri, tokenFile);
        error = null;
        return true;
    }

    private static bool TryReadOptionValue(
        string[] args,
        ref int index,
        string optionName,
        out string? value,
        out string? error)
    {
        string arg = args[index];
        if (string.Equals(arg, optionName, StringComparison.Ordinal))
        {
            if (index + 1 >= args.Length)
            {
                value = null;
                error = optionName + " requires a value.";
                return false;
            }

            index++;
            value = args[index];
            error = null;
            return true;
        }

        string prefix = optionName + "=";
        if (arg.StartsWith(prefix, StringComparison.Ordinal))
        {
            value = arg.Substring(prefix.Length);
            error = null;
            return true;
        }

        value = null;
        error = null;
        return false;
    }
}
